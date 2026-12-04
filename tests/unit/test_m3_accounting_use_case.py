"""M3 application layer: `ExecuteAccountingUseCase` — the accounting stage, one document at a time.

The engine already decides everything: §8's rules 4.1/4.2/4.3/4.4 propose,
§8/skipped-vs-needs-review's out-of-scope table skips (4.11/4.12/4.14), and the
`PostingEligibilityValidator` is the only word that may say ``POSTED``
(§8/posting-eligibility-gate). What these tests pin is the *orchestration* the application layer
owes them, because that is where the engine's guarantees are easiest to lose:

- **the sequence.** One mapping load, one classification, one `propose`, one `decide`, one
  clock read, one `append`. A second load could version one posting two ways; a second clock read
  could date one record two ways.
- **the review state is not dropped.** §6's projection composes flags from three producers on
  the `ProcessedDocument` while a rule reads the document, so the two are merged before the
  context is built: a signature flag M2 raised must still stop §8/posting-eligibility-gate's
  posting (A29's regression).
- **what is written, and what is not.** A decision that names an entry is appended — including
  a ``PROPOSED`` one, which is §8/posting-state-vs-review-state's audit evidence. A
  *document-level* refusal (no `Fecha` to date by, no TFD UUID to key by) names no entry, so
  nothing is appended and no clock is read: inventing §8/idempotency-fingerprint's identity is
  the one thing the ledger must never do.
- **the second balance gate aborts.** §8/posting-eligibility-gate is checked twice, deliberately.
  The validator's
  check is a review case; the commit-time check raises `UnbalancedJournalCommit`, is
  ``POSTED``-only, ``Decimal``-only, and runs *before* `append` — a ``POSTED`` record that does
  not balance is a writer bug, never a downgrade and never a partial write.

Independent collaborators are faked at their ports (a recording `MappingProvider`, a fake
`Clock`, the shared in-memory journal store), so a failure names the seam it belongs to. The real
propose/validator path is exercised end-to-end in ``test_m3_accounting_contract.py`` against the
versioned mapping YAML.

"""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from sat_descarga_masiva.application.ports.accounting import AccountMapping, FXSource
from sat_descarga_masiva.application.use_cases.execute_accounting import (
    AccountingResult,
    ExecuteAccountingUseCase,
    _assert_balanced_for_commit,
)
from sat_descarga_masiva.contabilidad.classification import AccountingCategory, Classification
from sat_descarga_masiva.contabilidad.journal import (
    JournalEntryRecord,
    JournalLine,
    JournalLineRecord,
    LineSide,
    PostingState,
    ProposedJournalEntry,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.contabilidad.rules.contract import PostingContext
from sat_descarga_masiva.contabilidad.rules.posting import SUPPORTED_RULES
from sat_descarga_masiva.contabilidad.validator import (
    PostingDecision,
    PostingEligibilityValidator,
)
from sat_descarga_masiva.domain.errors import MappingNotConfigured, UnbalancedJournalCommit
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.fiscal_document import (
    CfdiRelacionados,
    FiscalDocument,
    FiscalDocumentStatus,
    ParseOutcome,
)
from sat_descarga_masiva.domain.model.metadata_snapshot import MetadataSnapshot
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.raw_cfd import (
    RawCfd,
    RawConcepto,
    RawDoctoRelacionado,
    RawImpuestos,
    RawImpuestosDR,
    RawPago,
    RawPagos20,
    RawTraslado,
    RawTrasladoDR,
)
from sat_descarga_masiva.domain.model.review import ReviewFlag, ReviewFlags, ReviewFlagType
from sat_descarga_masiva.domain.model.source import ExtractedXml
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.fiscal.parse import build_fiscal_document
from sat_descarga_masiva.fiscal.projection import ProcessedDocument
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryJournalEntryStore,
    InMemoryMetadataSnapshotStore,
)

CONTRIBUTOR = Rfc("AAA010101AAA")
EMISOR = Rfc("BBB010101BBB")
#: Another managed client: the same CFDI belongs to two books under two charts
#: (§8/idempotency-fingerprint).
OTHER_CLIENT = Rfc("CCC010101CCC")
UUID = Uuid("333E4567-E89B-12D3-A456-426614174000")
SOURCE_HASH = "c" * 64
MAPPING_VERSION = "2026.01"
#: When the posting becomes durable (§8/posting-state-vs-review-state): the fake clock's one answer.
WHEN = datetime(2026, 2, 1, 9, 30, tzinfo=UTC)

#: The ClaveProdServ codes the fixture chart classifies (§8a/mapping-config).
GASTO = "84111506"
INVENTARIO = "53131600"
ACTIVO_FIJO = "43211500"

_ACCOUNTS = {
    AccountRole.INGRESOS: "401-001",
    AccountRole.CLIENTES: "105-001",
    AccountRole.CLEARING: "102-099",
    AccountRole.IVA_TRASLADADO_COBRADO: "208-001",
    AccountRole.IVA_TRASLADADO_NO_COBRADO: "209-001",
    AccountRole.GASTO: "601-001",
    AccountRole.INVENTARIO: "115-001",
    AccountRole.PROVEEDORES: "201-001",
    AccountRole.IVA_ACRED_PAGADO: "118-001",
    AccountRole.IVA_ACRED_PENDIENTE: "119-001",
}
_CLASSIFICATION = {
    GASTO: AccountingCategory.GASTO,
    INVENTARIO: AccountingCategory.INVENTARIO,
    ACTIVO_FIJO: AccountingCategory.ACTIVO_FIJO,
}


# --- the collaborators, faked at their ports (§8a/mapping-config, §12)
# ---------------------------------


class _Provider:
    """A `MappingProvider` that records who asked, so a double load cannot hide.

    ``configured=False`` is the §8a/mapping-config configuration failure, not a document outcome:
    it must raise rather than become one flag per document.

    """

    def __init__(self, mapping: AccountMapping | None = None, *, configured: bool = True) -> None:
        self.mapping = (
            mapping
            if mapping is not None
            else AccountMapping(MAPPING_VERSION, _ACCOUNTS, _CLASSIFICATION)
        )
        self.configured = configured
        self.asked: list[Rfc] = []

    def mapping_for(self, client_rfc: Rfc) -> AccountMapping:
        self.asked.append(client_rfc)
        if not self.configured:
            raise MappingNotConfigured(f"no account mapping for {client_rfc.value}")
        return self.mapping


class _Clock:
    """A `Clock` that counts: §8/posting-state-vs-review-state's ``recorded_at`` is read once
    per written record."""

    def __init__(self, now: datetime = WHEN) -> None:
        self._now = now
        self.calls = 0

    def now(self) -> datetime:
        self.calls += 1
        return self._now


@dataclass
class _Harness:
    """One wired use case plus the fakes a test may inspect after a run."""

    provider: _Provider
    store: InMemoryJournalEntryStore
    clock: _Clock
    use_case: ExecuteAccountingUseCase
    snapshots: InMemoryMetadataSnapshotStore | None = None

    def execute(
        self, processed: ProcessedDocument, *, contributor_rfc: Rfc = CONTRIBUTOR
    ) -> AccountingResult:
        return self.use_case.execute(processed, contributor_rfc=contributor_rfc)

    @property
    def records(self) -> tuple[JournalEntryRecord, ...]:
        """Everything the store holds, read back through the port's own reader."""
        return self.store.for_source(CONTRIBUTOR, UUID)


def _harness(*, provider: _Provider | None = None) -> _Harness:
    """The use case wired with the engine's real propose and validator
    (§8/posting-eligibility-gate, §8/rule-contract)."""
    resolved = provider if provider is not None else _Provider()
    store = InMemoryJournalEntryStore()
    clock = _Clock()
    return _Harness(
        provider=resolved,
        store=store,
        clock=clock,
        use_case=ExecuteAccountingUseCase(
            mapping=resolved,
            validator=PostingEligibilityValidator(resolved, supported_rules=SUPPORTED_RULES),
            store=store,
            clock=clock,
        ),
    )


def _raw(**overrides: object) -> RawCfd:
    """A coherent MXN PUE purchase as *source* facts, so a test can corrupt one."""
    base: dict[str, object] = {
        "tipo": "I",
        "version": "4.0",
        "moneda": "MXN",
        "tipo_cambio": None,
        "emisor_rfc": EMISOR.value,
        "receptor_rfc": CONTRIBUTOR.value,
        "conceptos": (RawConcepto(GASTO, "1", "100.00", "100.00", None),),
        "impuestos": RawImpuestos(
            traslados=(RawTraslado("002", "Tasa", "0.16", "16.00", "100.00"),),
            total_traslados="16.00",
        ),
        "total": "116.00",
        "uuid": UUID.value,
        "subtotal": "100.00",
        "fecha": "2024-05-15T10:30:00",
        "metodo_pago": "PUE",
    }
    base.update(overrides)
    return RawCfd(**base)  # type: ignore[arg-type]


def _document(
    *, status: FiscalDocumentStatus = FiscalDocumentStatus.VIGENTE, **overrides: object
) -> FiscalDocument:
    """A parseable document with a *resolved* status: §8/posting-eligibility-gate posts only a
    VIGENTE."""
    parsed = build_fiscal_document(_raw(**overrides), SOURCE_HASH)
    assert parsed.document is not None, (parsed.outcome, overrides)
    return replace(parsed.document, status=status)


def _processed(
    document: FiscalDocument | None = None,
    *,
    perspective: Perspective = Perspective.RECIBIDO,
    review_flags: ReviewFlags | None = None,
    quarantine_reason: str | None = None,
) -> ProcessedDocument:
    """The projection result the M2.8 stage would hand over (§6)."""
    return ProcessedDocument(
        outcome=ParseOutcome.PARSED,
        document=document if document is not None else _document(),
        perspective=perspective,
        review_flags=review_flags if review_flags is not None else ReviewFlags(),
        quarantine_reason=quarantine_reason,
    )


def _entry(decision: PostingDecision) -> ProposedJournalEntry:
    """The entry a decision names, asserted present — the readable half of every assertion."""
    assert decision.entry is not None, decision
    return decision.entry


def _flag_types(result: AccountingResult) -> list[ReviewFlagType]:
    return [flag.flag_type for flag in result.decision.review_flags]


def _legs(record: JournalEntryRecord) -> list[tuple[AccountRole, LineSide, str, str | None]]:
    return [
        (line.account_role, line.side, str(line.amount.amount), line.resolved_account)
        for line in record.lines
    ]


# --- A1-A4: the four built rules post, and the record is the decision (§8/rule-4-3 +
# §8/posting-state-vs-review-state) -------


def test_a1_a_received_pue_purchase_is_posted_and_appended() -> None:
    """A1 §8/rule-4-3 + §8/posting-eligibility-gate + §8/posting-state-vs-review-state: one
    POSTED verdict becomes exactly one durable record."""
    harness = _harness()
    result = harness.execute(_processed(_document()))

    assert result.decision.posting_state is PostingState.POSTED
    entry = _entry(result.decision)
    assert entry.rule_id == "4.3"
    assert result.record is not None
    assert result.record.posting_state is PostingState.POSTED
    assert result.record.entry_key == entry.fingerprint(MAPPING_VERSION).canonical()
    assert result.record.recorded_at == WHEN
    assert result.record.entry_date == date(2024, 5, 15)
    assert _legs(result.record) == [
        (AccountRole.GASTO, LineSide.DEBE, "100.00", "601-001"),
        (AccountRole.IVA_ACRED_PAGADO, LineSide.DEBE, "16.00", "118-001"),
        (AccountRole.CLEARING, LineSide.HABER, "116.00", "102-099"),
    ]
    assert harness.records == (
        result.record,
    )  # §8/posting-state-vs-review-state: appended once, readable back


_RULE_CASES = (
    pytest.param(
        Perspective.EMITIDO,
        "PUE",
        "4.1",
        [
            (AccountRole.CLEARING, LineSide.DEBE, "116.00", "102-099"),
            (AccountRole.INGRESOS, LineSide.HABER, "100.00", "401-001"),
            (AccountRole.IVA_TRASLADADO_COBRADO, LineSide.HABER, "16.00", "208-001"),
        ],
        id="4.1-emitido-pue",
    ),
    pytest.param(
        Perspective.EMITIDO,
        "PPD",
        "4.2",
        [
            (AccountRole.CLIENTES, LineSide.DEBE, "116.00", "105-001"),
            (AccountRole.INGRESOS, LineSide.HABER, "100.00", "401-001"),
            (AccountRole.IVA_TRASLADADO_NO_COBRADO, LineSide.HABER, "16.00", "209-001"),
        ],
        id="4.2-emitido-ppd",
    ),
    pytest.param(
        Perspective.RECIBIDO,
        "PPD",
        "4.4",
        [
            (AccountRole.GASTO, LineSide.DEBE, "100.00", "601-001"),
            (AccountRole.IVA_ACRED_PENDIENTE, LineSide.DEBE, "16.00", "119-001"),
            (AccountRole.PROVEEDORES, LineSide.HABER, "116.00", "201-001"),
        ],
        id="4.4-recibido-ppd",
    ),
)


@pytest.mark.parametrize(("perspective", "metodo_pago", "rule_id", "legs"), _RULE_CASES)
def test_a2_a4_every_built_rule_posts_and_resolves_every_leg(
    perspective: Perspective, metodo_pago: str, rule_id: str, legs: list[Any]
) -> None:
    """A2-A4 §8/rules-4-1-to-4-4 + §8a/mapping-config: the other three rows post with their
    accounts resolved."""
    harness = _harness()
    result = harness.execute(
        _processed(_document(metodo_pago=metodo_pago), perspective=perspective)
    )

    assert result.decision.posting_state is PostingState.POSTED
    assert _entry(result.decision).rule_id == rule_id
    assert result.record is not None
    assert _legs(result.record) == legs
    assert harness.records == (result.record,)


# --- A5-A7: §8/skipped-vs-needs-review's SKIPPED set, which is a decision and therefore persisted
# (§8/ledger-fact-invariant) -----


def test_a5_a_received_payroll_receipt_is_skipped_and_recorded() -> None:
    """A5 §8/skipped-vs-needs-review: rule 4.11 — `N` recibido is deliberately out of scope, so
    nothing posts."""
    harness = _harness()
    result = harness.execute(_processed(_document(tipo="N")))

    assert result.decision.posting_state is PostingState.SKIPPED
    assert result.decision.review_flags == ()  # a skip needs no human decision
    assert _entry(result.decision).rule_id == "4.11"
    assert result.record is not None
    assert result.record.posting_state is PostingState.SKIPPED
    assert result.record.lines == ()
    assert result.record.rule_id == "4.11"
    assert harness.records == (result.record,)


def test_a6_a_traslado_is_skipped_for_either_perspective() -> None:
    """A6 §8/skipped-vs-needs-review: rule 4.12 — `T` carries no financial operation, emitted or
    received."""
    for perspective in (Perspective.EMITIDO, Perspective.RECIBIDO):
        harness = _harness()
        result = harness.execute(_processed(_document(tipo="T"), perspective=perspective))

        assert result.decision.posting_state is PostingState.SKIPPED
        assert _entry(result.decision).rule_id == "4.12"
        assert harness.records[0].posting_state is PostingState.SKIPPED


def test_a7_a_received_retenciones_acuse_is_skipped_and_recorded() -> None:
    """A7 §8/skipped-vs-needs-review: rule 4.14 — `R` recibido feeds DIOT instead of the journal."""
    harness = _harness()
    result = harness.execute(_processed(_document(tipo="R")))

    assert result.decision.posting_state is PostingState.SKIPPED
    assert _entry(result.decision).rule_id == "4.14"
    assert harness.records[0].posting_state is PostingState.SKIPPED


# --- A9-A13: a refusal that names no entry writes nothing and reads no clock
# (§8/posting-state-vs-review-state) ------

#: What every document-level refusal asserts: `PROPOSED` with a reason, and no
#: §8/idempotency-fingerprint identity
#: to append under — inventing one is exactly what §8/posting-state-vs-review-state forbids.
_DOCUMENT_LEVEL = (
    "§8/posting-state-vs-review-state: the document itself could not be keyed or read, so the "
    "review fact attaches to"
    " the document and there is nothing to append"
)


def _assert_document_level(result: AccountingResult, harness: _Harness) -> None:
    assert result.decision.posting_state is PostingState.PROPOSED, _DOCUMENT_LEVEL
    assert result.decision.entry is None
    assert (
        result.decision.review_flags
    )  # §8/posting-state-vs-review-state: a refusal always says why
    assert result.record is None
    assert harness.records == ()
    assert (
        harness.clock.calls == 0
    )  # nothing became durable, so nothing was dated (§8/posting-state-vs-review-state)


def test_a9_an_unsupported_document_type_is_reviewed_never_posted() -> None:
    """A9 §8/skipped-vs-needs-review + §8/rule-table: an unbuilt row of §8's table waits for a
    human."""
    harness = _harness()
    result = harness.execute(_processed(_document(tipo="Z")))

    _assert_document_level(result, harness)
    assert _flag_types(result) == [ReviewFlagType.UNSUPPORTED_RULE]


def test_a9b_a_credit_note_without_a_relation_is_reviewed_on_the_document() -> None:
    """A9 §8a/egreso-cash-basis: `E` has rows now, but a note naming no original has none to
    mirror."""
    harness = _harness()
    result = harness.execute(_processed(_document(tipo="E"), perspective=Perspective.EMITIDO))

    _assert_document_level(result, harness)
    assert _flag_types(result) == [ReviewFlagType.EGRESO_RELATION_MISSING]


def test_a10_an_undetermined_perspective_is_never_decided_for_the_human() -> None:
    """A10 §8/perspective-router: an undetermined perspective is precisely what cannot be
    decided."""
    harness = _harness()
    result = harness.execute(_processed(_document(), perspective=Perspective.UNDETERMINED))

    _assert_document_level(result, harness)


def test_a11_a_document_without_a_fecha_cannot_be_dated_and_is_not_appended() -> None:
    """A11 §8a/fiscal-document-fecha + §8/posting-state-vs-review-state: no `Fecha` means no
    entry date, so no §8/idempotency-fingerprint identity."""
    harness = _harness()
    result = harness.execute(_processed(_document(fecha=None)))

    _assert_document_level(result, harness)
    assert ReviewFlagType.MISSING_SOURCE_FIELD in _flag_types(result)


def test_a12_a_document_without_a_tfd_uuid_cannot_be_keyed_and_is_not_appended() -> None:
    """A12 §8/idempotency-fingerprint: the TFD UUID is the identity; without it there is nothing
    to key."""
    harness = _harness()
    result = harness.execute(_processed(_document(uuid=None)))

    _assert_document_level(result, harness)
    assert ReviewFlagType.MISSING_POSTING_IDENTITY in _flag_types(result)


@pytest.mark.parametrize("metodo_pago", [None, "XYZ"], ids=["absent", "unknown"])
def test_a13_an_unknown_metodo_pago_chooses_neither_row_of_the_table(
    metodo_pago: str | None,
) -> None:
    """A13 §8/assumed-pue + §8/rules-4-1-to-4-4: presuming PUE would book a payment the
    document never stated."""
    harness = _harness()
    result = harness.execute(_processed(_document(metodo_pago=metodo_pago)))

    _assert_document_level(result, harness)
    assert _flag_types(result) == [ReviewFlagType.MISSING_SOURCE_FIELD]


# --- A8, A14-A18: a refusal that names an entry is still recorded
# (§8/posting-state-vs-review-state's audit evidence) -


def _assert_proposed_record(result: AccountingResult, harness: _Harness) -> JournalEntryRecord:
    """§8/posting-state-vs-review-state + §8/ledger-fact-invariant: a refusal is real evidence —
    `PROPOSED`, dated, appended, never posted."""
    assert result.decision.posting_state is PostingState.PROPOSED
    assert result.decision.review_flags
    assert result.record is not None
    assert result.record.posting_state is PostingState.PROPOSED
    assert result.record.recorded_at == WHEN
    assert harness.records == (result.record,)
    assert harness.clock.calls == 1
    return result.record


def test_a8_an_issued_payroll_draft_names_a_zero_line_entry_never_a_skip() -> None:
    """A8 §8a/payroll-withholding-drafts: `N` *emitido* is a draft — a recorded, zero-line
    `NEEDS_REVIEW`, never a skip."""
    harness = _harness()
    result = harness.execute(_processed(_document(tipo="N"), perspective=Perspective.EMITIDO))

    record = _assert_proposed_record(result, harness)
    assert (
        record.rule_id == "4.10"
    )  # §8/idempotency-fingerprint: keyed by the rule that raised the draft
    assert record.lines == ()
    assert record.entry_date == date(2024, 5, 15)
    assert _flag_types(result) == [ReviewFlagType.PAYROLL_DRAFT_UNSUPPORTED]


def test_a14_an_unresolved_source_state_is_refused_and_the_refusal_is_recorded() -> None:
    """A14 §8/posting-eligibility-gate + §8/idempotency-fingerprint: nothing uncertain is
    posted, and the entry it refused is explainable."""
    harness = _harness()
    result = harness.execute(_processed(_document(status=FiscalDocumentStatus.UNKNOWN)))

    record = _assert_proposed_record(result, harness)
    assert record.posting_state is not PostingState.POSTED
    assert _legs(record) == [
        (AccountRole.GASTO, LineSide.DEBE, "100.00", None),
        (AccountRole.IVA_ACRED_PAGADO, LineSide.DEBE, "16.00", None),
        (AccountRole.CLEARING, LineSide.HABER, "116.00", None),
    ]


def test_a14_a_cancelled_document_without_a_date_is_proposed_not_skipped() -> None:
    """A14 §8a/cancellation-dating: a cancelled source with no posted history is 4.15a — and 4.15a
    needs its date.

    The projection can already carry ``CANCELLED`` (the metadata join is one way to learn it),
    and the answer it is owed is the skip: nothing was posted, so nothing is reversed and no
    human decision is needed (§8/skipped-vs-needs-review). What the engine must not do is date
    that skip by the invoice's ``Fecha``: with no ``FechaCancelacion`` there is no key to record
    under, so the refusal lands on the document and nothing is appended.

    """
    harness = _harness()
    result = harness.execute(_processed(_document(status=FiscalDocumentStatus.CANCELLED)))

    assert result.decision.posting_state is PostingState.PROPOSED
    assert result.decision.entry is None
    assert result.record is None
    assert _flag_types(result) == [ReviewFlagType.MISSING_SOURCE_FIELD]
    assert harness.records == ()
    assert harness.clock.calls == 0


def test_a15_a_foreign_currency_document_posts_at_the_rate_it_states() -> None:
    """A15 §8a/fx-source-rate + §8a/fx-valuation-evidence: the document's own TipoCambio values
    the entry, and the evidence stays."""
    harness = _harness()
    result = harness.execute(_processed(_document(moneda="USD", tipo_cambio="17.5")))

    record = result.record
    assert record is not None
    assert result.decision.posting_state is PostingState.POSTED
    assert harness.records == (record,)
    # §8a/fx-rounding — every leg is converted at the stated rate and rounded once, in pesos.
    assert _legs(record) == [
        (AccountRole.GASTO, LineSide.DEBE, "1750.00", "601-001"),
        (AccountRole.IVA_ACRED_PAGADO, LineSide.DEBE, "280.00", "118-001"),
        (AccountRole.CLEARING, LineSide.HABER, "2030.00", "102-099"),
    ]
    # §8a/fx-valuation-evidence — the conversion is recorded with the posting it produced.
    assert record.valuation_rate == Decimal("17.5")
    assert record.valuation_source is FXSource.SOURCE_DOCUMENT
    assert record.valuation_date == date(2024, 5, 15)


def test_a15b_a_foreign_currency_document_that_states_no_rate_is_proposed() -> None:
    """A15 §8/fx-rate-port + §8a/fx-ambiguous-refusal: no stated rate and no configured rung ⇒
    `AMBIGUOUS_FX`, no guess."""
    harness = _harness()
    result = harness.execute(_processed(_document(moneda="USD")))

    record = _assert_proposed_record(result, harness)
    assert _flag_types(result) == [ReviewFlagType.AMBIGUOUS_FX]
    # §8a/fx-valuation-evidence — nothing was converted, so no valuation evidence is recorded.
    assert (record.valuation_date, record.valuation_source, record.valuation_rate) == (
        None,
        None,
        None,
    )


def test_a16_an_unmapped_role_is_never_defaulted_to_an_account() -> None:
    """A16 §8a/mapping-config: a role the chart does not name is `None`, not something plausible."""
    harness = _harness(
        provider=_Provider(
            AccountMapping(MAPPING_VERSION, {AccountRole.GASTO: "601-001"}, _CLASSIFICATION)
        )
    )
    result = harness.execute(_processed(_document()))

    record = _assert_proposed_record(result, harness)
    assert ReviewFlagType.UNMAPPED_ACCOUNT in _flag_types(result)
    # nothing was posted, so no leg claims an account: a refused decision resolves nothing and
    # the record says exactly that rather than showing the one role that did resolve
    assert {line.resolved_account for line in record.lines} == {None}
    assert result.decision.accounts == {}


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(
            {"conceptos": (RawConcepto("99999999", "1", "100.00", "100.00", None),)},
            id="unclassified-product",
        ),
        pytest.param(
            {"conceptos": (RawConcepto(ACTIVO_FIJO, "1", "100.00", "100.00", None),)},
            id="capital-goods",
        ),
        pytest.param({"conceptos": ()}, id="no-conceptos"),
    ],
)
def test_a17_a_purchase_that_does_not_classify_is_reviewed_whole(overrides: dict[str, Any]) -> None:
    """A17 §8/classification-account-role + §8/rule-contract: the rule refuses the whole
    document and proposes no legs at all."""
    harness = _harness()
    result = harness.execute(_processed(_document(**overrides)))

    record = _assert_proposed_record(result, harness)
    assert record.rule_id == "4.3"  # §8/idempotency-fingerprint: keyed by the rule that refused it
    assert record.lines == ()
    assert record.entry_date == date(2024, 5, 15)


def test_a18_a_documents_own_review_flag_outranks_the_posting_decision() -> None:
    """A18 §8/posting-eligibility-gate: an unresolved review flag on the document stops the
    posting it would post."""
    flagged = replace(
        _document(),
        review_flags=ReviewFlags(
            (ReviewFlag(ReviewFlagType.CFDI_SIGNATURE, "the signature did not verify"),)
        ),
    )
    harness = _harness()
    result = harness.execute(_processed(flagged))

    record = _assert_proposed_record(result, harness)
    assert _flag_types(result) == [ReviewFlagType.CFDI_SIGNATURE]
    assert record.posting_state is PostingState.PROPOSED


# --- A19-A24: the collaborators are touched exactly as often as §8 allows ------------------


class _RecordingValidator:
    """The engine's validator, wrapped to record what ``decide`` was handed (§8a/mapping-config).

    ``mapping`` is what makes a decision's outcome versioned (§8/idempotency-fingerprint), so
    *which* object reached it — and how many times — is part of the contract, not an
    implementation detail.

    """

    def __init__(self, inner: PostingEligibilityValidator) -> None:
        self.inner = inner
        self.calls = 0
        self.mappings: list[AccountMapping | None] = []

    def decide(
        self,
        request: PostingContext,
        proposal: Any,
        *,
        mapping: AccountMapping | None = None,
        valued: Any = None,
    ) -> PostingDecision:
        self.calls += 1
        self.mappings.append(mapping)
        return self.inner.decide(request, proposal, mapping=mapping, valued=valued)


class _SpyMapping(AccountMapping):
    """A chart that records which documents ``classify`` was asked about (§8a/mapping-config).

    Observing *asking* is the only way §8a/mapping-config's gate is visible: the emitter-side
    rules ignore the answer, so a document that should never have been classified would look
    identical. ``asked`` is attached with ``object.__setattr__`` because `AccountMapping` is
    frozen.

    """

    asked: list[FiscalDocument]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        object.__setattr__(self, "asked", [])

    def classify(self, document: FiscalDocument) -> Classification:
        self.asked.append(document)
        return super().classify(document)


def test_a19_the_mapping_is_loaded_once_and_the_same_object_reaches_the_validator() -> None:
    """A19 §8a/mapping-config + §8/idempotency-fingerprint: one load, one version — a second
    load could version a posting twice."""
    provider = _Provider()
    store = InMemoryJournalEntryStore()
    clock = _Clock()
    validator = _RecordingValidator(
        PostingEligibilityValidator(provider, supported_rules=SUPPORTED_RULES)
    )
    use_case = ExecuteAccountingUseCase(
        mapping=provider, validator=validator, store=store, clock=clock
    )

    result = use_case.execute(_processed(_document()), contributor_rfc=CONTRIBUTOR)

    assert provider.asked == [CONTRIBUTOR]
    assert validator.calls == 1
    assert validator.mappings == [provider.mapping]  # the very object that was loaded
    assert result.record is not None
    assert result.record.mapping_version == MAPPING_VERSION


def test_a20_an_unconfigured_client_stops_the_stage_instead_of_flagging_every_document() -> None:
    """A20 §8a/mapping-config: a missing chart of accounts is a configuration failure, not a
    review case."""
    harness = _harness(provider=_Provider(configured=False))

    with pytest.raises(MappingNotConfigured):
        harness.execute(_processed(_document()))

    assert harness.records == ()
    assert harness.clock.calls == 0


def test_a21_only_a_received_income_comprobante_asks_the_classification_table() -> None:
    """A21 §8a/mapping-config: §8/rule-4-3 + §8/rule-4-4's base role is the *only* thing a chart
    has to classify."""
    spy = _SpyMapping(MAPPING_VERSION, _ACCOUNTS, _CLASSIFICATION)
    harness = _harness(provider=_Provider(spy))

    # an emitted document: §8/rule-4-1 + §8/rule-4-2 fix the base role, so the chart is never
    # consulted
    emitted = harness.execute(
        _processed(
            _document(conceptos=(RawConcepto("99999999", "1", "100.00", "100.00", None),)),
            perspective=Perspective.EMITIDO,
        )
    )
    assert emitted.decision.posting_state is PostingState.POSTED
    assert spy.asked == []

    # a received purchase: §8/rule-4-3's base role *is* the client's classification decision
    harness.execute(_processed(_document()))
    assert len(spy.asked) == 1


def test_a22_a_received_document_that_is_not_an_ingreso_is_never_classified() -> None:
    """A22 §8/skipped-vs-needs-review + §8a/mapping-config: a skip is decided without asking a
    question it does not need."""
    spy = _SpyMapping(MAPPING_VERSION, _ACCOUNTS, _CLASSIFICATION)
    harness = _harness(provider=_Provider(spy))

    for tipo in ("T", "N", "R"):
        result = harness.execute(_processed(_document(tipo=tipo)))
        assert result.decision.posting_state is PostingState.SKIPPED

    assert spy.asked == []


def test_a23_the_clock_is_read_once_per_written_record_and_never_without_one() -> None:
    """A23 §8/posting-state-vs-review-state: ``recorded_at`` is when the posting became durable
    — one fact, one moment."""
    posted = _harness()
    posted.execute(_processed(_document()))
    assert posted.clock.calls == 1

    # a refusal that names an entry is still a durable fact, so it is dated too
    refused = _harness()
    refused.execute(_processed(_document(moneda="USD")))
    assert refused.clock.calls == 1

    # a document-level refusal writes nothing, so there is no moment to record
    unmatched = _harness()
    unmatched.execute(_processed(_document(uuid=None)))
    assert unmatched.clock.calls == 0


def test_a24_the_result_carries_no_second_posting_state_vocabulary() -> None:
    """A24 §8/posting-state-vs-review-state: the verdict lives on the decision; a record exists
    iff one was named."""
    harness = _harness()
    posted = harness.execute(_processed(_document()))
    assert posted.record is not None
    assert posted.decision.entry is not None
    assert not hasattr(
        posted, "posting_state"
    )  # nothing to drift from §8/posting-state-vs-review-state's words
    assert posted.decision.posting_state is posted.record.posting_state

    refused = _harness().execute(_processed(_document(uuid=None)))
    assert refused.decision.entry is None
    assert refused.record is None


# --- A26-A30: the commit gates, and the one guard that runs before anything else -----------


def _line(role: AccountRole, key: str, side: LineSide, amount: str) -> JournalLine:
    """One proposed leg, hand-built so the balance gate can be reached with bad arithmetic."""
    return JournalLine(
        account_role=role, line_key=key, side=side, amount=NormalizedAmount(Decimal(amount))
    )


def _journal_line(
    ordinal: int, role: AccountRole, side: LineSide, amount: str, account: str | None
) -> JournalLineRecord:
    """One *written* leg, hand-built for the same reason."""
    return JournalLineRecord(
        account_role=role,
        line_key=f"leg-{ordinal}",
        ordinal=ordinal,
        side=side,
        amount=NormalizedAmount(Decimal(amount)),
        resolved_account=account,
    )


def _unbalanced_entry() -> ProposedJournalEntry:
    """A proposal whose `Debe` is 100.00 and `Haber` 90.00 — §8/posting-eligibility-gate's exact
    failure."""
    return ProposedJournalEntry(
        rule_id="4.3",
        rule_version="1",
        contributor_rfc=CONTRIBUTOR,
        source_uuid=UUID,
        source_hash=SOURCE_HASH,
        entry_date=date(2024, 5, 15),
        lines=(
            _line(AccountRole.GASTO, "base", LineSide.DEBE, "100.00"),
            _line(AccountRole.CLEARING, "clearing", LineSide.HABER, "90.00"),
        ),
    )


def _unbalanced_record(posting_state: PostingState) -> JournalEntryRecord:
    """The record a buggy writer would hand the store: every leg resolved, and out of balance."""
    return JournalEntryRecord(
        entry_key='["AAA010101AAA","333E4567","4.3","1","","2026.01"]',
        contributor_rfc=CONTRIBUTOR,
        source_uuid=UUID,
        source_hash=SOURCE_HASH,
        rule_id="4.3",
        rule_version="1",
        mapping_version=MAPPING_VERSION,
        policy_version="1",
        posting_state=posting_state,
        entry_date=date(2024, 5, 15),
        recorded_at=WHEN,
        lines=(
            _journal_line(0, AccountRole.GASTO, LineSide.DEBE, "100.00", "601-001"),
            _journal_line(1, AccountRole.CLEARING, LineSide.HABER, "90.00", "102-099"),
        ),
    )


def _balanced_record() -> JournalEntryRecord:
    """The same two legs, correctly balanced: what the gate must let through."""
    return replace(
        _unbalanced_record(PostingState.POSTED),
        lines=(
            _journal_line(0, AccountRole.GASTO, LineSide.DEBE, "100.00", "601-001"),
            _journal_line(1, AccountRole.CLEARING, LineSide.HABER, "100.00", "102-099"),
        ),
    )


def _skipped_record() -> JournalEntryRecord:
    """§8/skipped-vs-needs-review: a skip carries no legs at all, so it has no balance to be
    held to."""
    return replace(
        _unbalanced_record(PostingState.PROPOSED), posting_state=PostingState.SKIPPED, lines=()
    )


@dataclass
class _StubVerdict:
    """A `PostingDecision`-shaped verdict whose record contradicts §8/posting-eligibility-gate —
    a writer bug."""

    entry: ProposedJournalEntry
    record: JournalEntryRecord

    def to_record(self, *, recorded_at: datetime) -> JournalEntryRecord:
        return replace(self.record, recorded_at=recorded_at)


class _StubValidator:
    """Answers with one hand-built verdict, so the commit gate can be reached directly."""

    def __init__(self, verdict: _StubVerdict) -> None:
        self.verdict = verdict
        self.calls = 0

    def decide(
        self,
        request: PostingContext,
        proposal: Any,
        *,
        mapping: AccountMapping | None = None,
        valued: Any = None,
    ) -> _StubVerdict:
        self.calls += 1
        return self.verdict


def test_a26_re_running_the_same_document_appends_one_record() -> None:
    """A26 §8/posting-state-vs-review-state: a posting state is assigned once, so a re-run adds
    no second fact."""
    harness = _harness()
    first = harness.execute(_processed(_document()))
    second = harness.execute(_processed(_document()))

    assert first.record is not None
    assert first.record == second.record
    assert harness.records == (first.record,)


def test_a27_a_posted_record_that_does_not_balance_aborts_before_the_append() -> None:
    """A27 §8/posting-eligibility-gate: the second gate is defense in depth — it aborts, and it
    never downgrades."""
    store = InMemoryJournalEntryStore()
    clock = _Clock()
    use_case = ExecuteAccountingUseCase(
        mapping=_Provider(),
        validator=_StubValidator(
            _StubVerdict(entry=_unbalanced_entry(), record=_unbalanced_record(PostingState.POSTED))
        ),
        store=store,
        clock=clock,
    )

    with pytest.raises(UnbalancedJournalCommit):
        use_case.execute(_processed(_document()), contributor_rfc=CONTRIBUTOR)

    assert (
        store.for_source(CONTRIBUTOR, UUID) == ()
    )  # §8/posting-state-vs-review-state: nothing half-written


def test_a28_the_commit_time_gate_only_holds_posted_records_to_the_balance() -> None:
    """A28 §8/skipped-vs-needs-review + §8/posting-state-vs-review-state: a skip has no legs, a
    refusal is not a commitment — neither is blocked."""
    _assert_balanced_for_commit(_balanced_record())  # a real POSTED record passes
    _assert_balanced_for_commit(_unbalanced_record(PostingState.PROPOSED))
    _assert_balanced_for_commit(_skipped_record())


def test_a29_a_flag_carried_only_by_the_projection_still_stops_the_posting() -> None:
    """A29 §6/§8/posting-eligibility-gate: M2's flags ride the projection, so merging them is
    not optional."""
    flagged = _processed(
        _document(),
        review_flags=ReviewFlags(
            (ReviewFlag(ReviewFlagType.CFDI_SIGNATURE, "the projection rejected the signature"),)
        ),
    )
    assert flagged.document is not None
    assert flagged.document.review_flags.open_flags() == ()  # nothing on the document itself

    harness = _harness()
    result = harness.execute(flagged)

    assert result.decision.posting_state is PostingState.PROPOSED
    assert _flag_types(result) == [ReviewFlagType.CFDI_SIGNATURE]
    assert result.record is not None
    assert result.record.posting_state is PostingState.PROPOSED


def test_a30_a_projection_with_no_document_is_a_calling_error_not_a_document_outcome() -> None:
    """A30 §6: a quarantined artifact was never projectable, so there is nothing to account."""
    harness = _harness()
    quarantined = ProcessedDocument(
        outcome=ParseOutcome.PARSED,
        document=None,
        perspective=Perspective.RECIBIDO,
        quarantine_reason="the TFD UUID disagrees with the artifact's own name",
    )

    with pytest.raises(ValueError):
        harness.execute(quarantined)

    # nothing downstream ran at all: no chart read, no mapping version, no timestamp
    assert harness.provider.asked == []
    assert harness.records == ()
    assert harness.clock.calls == 0


# --- A31: the metadata join resolves the source state (§6a/live-status-verification +
# §8/posting-eligibility-gate) -----------------------

#: When the SAT was read (§6): a metadata observation's own instant, distinct from the posting's.
RETRIEVED_AT = datetime(2026, 1, 20, 9, 30, tzinfo=UTC)


def _observation(
    status: FiscalDocumentStatus,
    *,
    retrieved_at: datetime = RETRIEVED_AT,
    cancellation_date: date | None = None,
) -> MetadataSnapshot:
    """The metadata fact M2.6 does not carry: the SAT's last word on one CFDI (§6)."""
    return MetadataSnapshot(
        uuid=UUID,
        contributor_rfc=CONTRIBUTOR,
        status=status,
        retrieved_at=retrieved_at,
        source_hash=SOURCE_HASH,
        cancellation_date=cancellation_date,
    )


def _harness_joined(*observations: MetadataSnapshot) -> _Harness:
    """The use case wired with a metadata store holding ``observations``
    (§6a/live-status-verification)."""
    provider = _Provider()
    store = InMemoryJournalEntryStore()
    clock = _Clock()
    snapshots = InMemoryMetadataSnapshotStore()
    for observation in observations:
        snapshots.append(observation)
    return _Harness(
        provider=provider,
        store=store,
        clock=clock,
        use_case=ExecuteAccountingUseCase(
            mapping=provider,
            validator=PostingEligibilityValidator(provider, supported_rules=SUPPORTED_RULES),
            store=store,
            clock=clock,
            snapshots=snapshots,
        ),
        snapshots=snapshots,
    )


def test_a31_a_vigente_observation_resolves_the_unknown_status_and_the_document_posts() -> None:
    """A31 §6a/live-status-verification + §8/posting-eligibility-gate: M2.6's UNKNOWN is joined
    to the SAT's word, so eligibility follows it."""
    harness = _harness_joined(_observation(FiscalDocumentStatus.VIGENTE))
    result = harness.execute(_processed(_document(status=FiscalDocumentStatus.UNKNOWN)))

    assert result.decision.posting_state is PostingState.POSTED
    assert result.record is not None
    assert result.record.posting_state is PostingState.POSTED


def test_a31_a_cancelled_observation_skips_a_source_that_was_never_posted() -> None:
    """A31 §8/posting-eligibility-gate + §8/cancellation-temporal: the SAT's cancellation outranks
    the projection's VIGENTE.

    Nothing was posted, so there is no fact to reverse: 4.15a answers with ``SKIPPED``, carries
    no legs and is dated by the cancellation's own ``FechaCancelacion`` (§8a/cancellation-dating)
    — never by the document's ``Fecha``, which says nothing about when the cancellation took
    effect.

    """
    harness = _harness_joined(
        _observation(FiscalDocumentStatus.CANCELLED, cancellation_date=CANCELLED_ON)
    )
    result = harness.execute(_processed(_document(status=FiscalDocumentStatus.VIGENTE)))

    assert result.decision.posting_state is PostingState.SKIPPED
    assert result.decision.review_flags == ()
    assert _entry(result.decision) is not None
    assert _entry(result.decision).rule_id == "4.15a"
    assert _entry(result.decision).entry_date == CANCELLED_ON
    assert result.record is not None
    assert result.record.lines == ()
    assert ReviewFlagType.INELIGIBLE_SOURCE_STATE not in _flag_types(result)


def test_a31_without_an_observation_the_document_stays_unresolved_and_nothing_is_posted() -> None:
    """A31 §6a/live-status-verification: with no metadata fact there is no eligibility — UNKNOWN
    is never presumed."""
    harness = _harness_joined()  # a store, but no observation for this CFDI
    result = harness.execute(_processed(_document(status=FiscalDocumentStatus.UNKNOWN)))

    assert result.decision.posting_state is PostingState.PROPOSED
    assert ReviewFlagType.UNKNOWN_SOURCE_STATE in _flag_types(result)


# --- T1/T2: §8/cancellation-temporal's cancellation reversal, end to end
# (§8/posting-state-vs-review-state + §8/cancellation-temporal) ---------------------

#: The cancellation's effective date: later than the invoice and the posting, and never either.
CANCELLED_ON = date(2026, 2, 3)
#: A later observation instant, so the *latest* fact is the cancellation
#: (§6a/live-status-verification).
CANCELLED_AT = datetime(2026, 2, 4, 9, 30, tzinfo=UTC)


def _posted(harness: _Harness) -> JournalEntryRecord:
    """Post the purchase once and hand back the durable fact the reversal must mirror."""
    result = harness.execute(_processed(_document()))
    assert result.record is not None, result.decision
    assert result.record.posting_state is PostingState.POSTED
    return result.record


def _cancel(harness: _Harness, *, cancellation_date: date | None) -> None:
    """Append the SAT's later cancellation, the fact 4.15 is written for (§6)."""
    assert harness.snapshots is not None, "this harness has no metadata store wired"
    harness.snapshots.append(
        _observation(
            FiscalDocumentStatus.CANCELLED,
            retrieved_at=CANCELLED_AT,
            cancellation_date=cancellation_date,
        )
    )


def test_a34_a_cancellation_after_posting_appends_an_exact_reversal() -> None:
    """A34 §8/posting-state-vs-review-state + §8/idempotency-fingerprint: the posted fact is
    permanent, so the correction is a new mirror entry."""
    harness = _harness_joined(_observation(FiscalDocumentStatus.VIGENTE))
    original = _posted(harness)

    _cancel(harness, cancellation_date=CANCELLED_ON)
    result = harness.execute(_processed(_document()))

    assert result.decision.posting_state is PostingState.PROPOSED
    assert _flag_types(result) == [ReviewFlagType.CANCELLED_AFTER_POSTING]
    assert result.record is not None
    assert result.record.rule_id == "4.15b"
    assert result.record.entry_date == CANCELLED_ON
    assert _legs(result.record) == [
        (AccountRole.GASTO, LineSide.HABER, "100.00", "601-001"),
        (AccountRole.IVA_ACRED_PAGADO, LineSide.HABER, "16.00", "118-001"),
        (AccountRole.CLEARING, LineSide.DEBE, "116.00", "102-099"),
    ]
    assert [line.resolved_account for line in result.record.lines] == [
        line.resolved_account for line in original.lines
    ]


def test_a34_the_original_posting_stays_exactly_as_it_was_recorded() -> None:
    """A34 §8/posting-state-vs-review-state: append-only means the reversal cannot rewrite the
    fact it compensates."""
    harness = _harness_joined(_observation(FiscalDocumentStatus.VIGENTE))
    original = _posted(harness)

    _cancel(harness, cancellation_date=CANCELLED_ON)
    harness.execute(_processed(_document()))

    assert harness.store.get(original.entry_key) == original
    assert original.posting_state is PostingState.POSTED
    assert original.entry_date == date(2024, 5, 15)


def test_a35_a_retried_cancellation_is_the_same_record_not_a_second_one() -> None:
    """A35 §8/idempotency-fingerprint: the retry derives the identical key, so the append is a
    no-op."""
    harness = _harness_joined(_observation(FiscalDocumentStatus.VIGENTE))
    _posted(harness)

    _cancel(harness, cancellation_date=CANCELLED_ON)
    first = harness.execute(_processed(_document()))
    second = harness.execute(_processed(_document()))

    assert first.record is not None
    assert second.record == first.record
    assert second.record.entry_key == first.record.entry_key
    assert len(harness.records) == 2  # the original posting and the one reversal


def test_a36_a_cancellation_with_no_effective_date_writes_nothing() -> None:
    """A36 §8a/fiscal-event-kind + §8/posting-state-vs-review-state: an undated reversal is
    never invented, so nothing is appended."""
    harness = _harness_joined(_observation(FiscalDocumentStatus.VIGENTE))
    original = _posted(harness)

    _cancel(harness, cancellation_date=None)
    result = harness.execute(_processed(_document()))

    assert result.decision.posting_state is PostingState.PROPOSED
    assert result.decision.entry is None
    assert result.record is None
    assert _flag_types(result) == [ReviewFlagType.MISSING_SOURCE_FIELD]
    assert harness.records == (original,)
    assert harness.clock.calls == 1  # only the original posting was dated


def test_a37_a_cancelled_source_that_was_never_posted_writes_nothing() -> None:
    """A37 §8a/cancellation-dating + §8/posting-state-vs-review-state: no cancellation date and
    nothing posted means nothing is recorded.

    The invoice's ``Fecha`` is not a cancellation date, so 4.15a refuses on the document instead
    of appending a ``SKIPPED`` row under a date the cancellation never asserted.

    """
    harness = _harness_joined(_observation(FiscalDocumentStatus.CANCELLED))
    result = harness.execute(_processed(_document(status=FiscalDocumentStatus.VIGENTE)))

    assert result.decision.posting_state is PostingState.PROPOSED
    assert result.decision.entry is None
    assert result.record is None
    assert _flag_types(result) == [ReviewFlagType.MISSING_SOURCE_FIELD]
    assert harness.records == ()
    assert harness.clock.calls == 0


# --- T23: a REP is accounted against the ledger, not against what it states (§8/rule-4-5a +
# §8/rep-4-5) --

#: The CFDI a REP settles — its own UUID, never the REP's (§8/idempotency-fingerprint).
ORIGINAL = Uuid("111E4567-E89B-12D3-A456-426614174000")


def _original(**overrides: object) -> RawDoctoRelacionado:
    """The `DoctoRelacionado` a REP states: a fully paid MXN invoice carrying 16.00 of IVA."""
    base: dict[str, object] = {
        "id_documento": ORIGINAL.value,
        "moneda_dr": "MXN",
        "num_parcialidad": "1",
        "imp_saldo_ant": "116.00",
        "imp_pagado": "116.00",
        "objeto_imp_dr": "01",
        "imp_saldo_insoluto": "0.00",
        "impuestos_dr": RawImpuestosDR(
            traslados_dr=(
                RawTrasladoDR(
                    base_dr="100.00",
                    impuesto_dr="002",
                    tipo_factor_dr="Tasa",
                    tasa_o_cuota_dr="0.16",
                    importe_dr="16.00",
                ),
            )
        ),
    }
    base.update(overrides)
    return RawDoctoRelacionado(**base)  # type: ignore[arg-type]


def _rep_document() -> FiscalDocument:
    """A `P` comprobante: the client issued the invoice this collection settles (EMITIDO)."""
    raw = RawCfd(
        tipo="P",
        version="4.0",
        moneda="MXN",
        tipo_cambio=None,
        emisor_rfc=CONTRIBUTOR.value,
        receptor_rfc=EMISOR.value,
        conceptos=(RawConcepto("84111506", "1", "0.00", "0.00", None),),
        impuestos=RawImpuestos(),
        total="0.00",
        subtotal="0.00",
        uuid=UUID.value,
        fecha="2024-03-15T10:30:00",
        metodo_pago=None,
        pagos=RawPagos20(
            version="2.0",
            pagos=(
                RawPago(
                    fecha_pago="2024-04-01T09:00:00",
                    forma_de_pago_p="03",
                    moneda_p="MXN",
                    monto="116.00",
                    doctos_relacionados=(_original(),),
                ),
            ),
        ),
    )
    parsed = build_fiscal_document(raw, SOURCE_HASH)
    assert parsed.document is not None, parsed.outcome
    return replace(parsed.document, status=FiscalDocumentStatus.VIGENTE)


def _posted_original() -> JournalEntryRecord:
    """The client's books holding the settled CFDI as a `POSTED` entry — §8/rep-4-5's presence
    seam."""
    return JournalEntryRecord(
        entry_key='["AAA010101AAA","111E4567","4.1","1","","2026.01"]',
        contributor_rfc=CONTRIBUTOR,
        source_uuid=ORIGINAL,
        source_hash=SOURCE_HASH,
        rule_id="4.1",
        rule_version="1",
        mapping_version=MAPPING_VERSION,
        policy_version="1",
        posting_state=PostingState.POSTED,
        entry_date=date(2024, 3, 15),
        recorded_at=WHEN,
        lines=(
            _journal_line(0, AccountRole.CLEARING, LineSide.DEBE, "116.00", "102-099"),
            _journal_line(1, AccountRole.INGRESOS, LineSide.HABER, "100.00", "401-001"),
            _journal_line(
                2, AccountRole.IVA_TRASLADADO_COBRADO, LineSide.HABER, "16.00", "208-001"
            ),
        ),
    )


def test_a23_a_rep_is_accounted_against_the_ledger_the_client_holds() -> None:
    """T23 §8/rule-4-5a + §8/rep-4-5: the store, not the REP, says whether the original was ever
    booked.

    A REP states payments, never that the CFDI it settles was ever posted, so the application
    layer resolves that presence from the store and the rule reads it as `posted_source_uuids`.
    With no `POSTED` original the collection is refused — and the refusal is still recorded for
    review; once the client's books hold the original as `POSTED`, the same REP reclassifies it
    and posts.

    """
    collected = _processed(_rep_document(), perspective=Perspective.EMITIDO)

    refused = _harness().execute(collected)
    assert refused.decision.posting_state is PostingState.PROPOSED
    assert _flag_types(refused) == [ReviewFlagType.MISSING_REP_ORIGINAL]
    assert (
        refused.record is not None
    )  # §8/posting-state-vs-review-state: the refusal is the audit evidence

    harness = _harness()
    harness.store.append(_posted_original())  # nothing but the ledger changed
    settled = harness.execute(collected)

    assert settled.decision.posting_state is PostingState.POSTED
    assert settled.record is not None
    assert settled.record.rule_id == "4.5a"
    assert _legs(settled.record) == [
        (AccountRole.CLEARING, LineSide.DEBE, "116.00", "102-099"),
        (AccountRole.CLIENTES, LineSide.HABER, "116.00", "105-001"),
        (AccountRole.IVA_TRASLADADO_NO_COBRADO, LineSide.DEBE, "16.00", "209-001"),
        (AccountRole.IVA_TRASLADADO_COBRADO, LineSide.HABER, "16.00", "208-001"),
    ]
    assert harness.records == (
        settled.record,
    )  # §8/posting-state-vs-review-state: appended once, readable back


# --- A32-A33: §8a/egreso-cash-basis's originals, read through the three ports
# ---------------------------


class _Documents:
    """A `DocumentRepository` holding one row per UUID, recording whose books were asked.

    The contributor is recorded too: a related document is looked up in the *contributor's*
    projection, so "which UUID" alone does not say what was read (§4/§7).
    """

    def __init__(self, records: dict[Uuid, DocumentRecord]) -> None:
        self._records = records
        self.asked: list[Uuid] = []
        self.asked_for: list[Rfc] = []

    def get(self, contributor_rfc: Rfc, uuid: Uuid) -> DocumentRecord | None:
        self.asked.append(uuid)
        self.asked_for.append(contributor_rfc)
        return self._records.get(uuid)

    def save(self, record: DocumentRecord) -> None:
        raise AssertionError("the accounting stage never writes a document projection")


class _Xml:
    """An `ExtractedXmlReader` that only knows the UUIDs it was given."""

    def __init__(self, payloads: dict[str, bytes]) -> None:
        self._payloads = payloads
        self.reads: list[str] = []

    def read(self, artifact: ExtractedXml) -> bytes:
        self.reads.append(artifact.uuid)
        return self._payloads[artifact.uuid]


class _Parser:
    """A `FiscalXmlParser` answering with one fixed source, counting its calls."""

    def __init__(self, raw: RawCfd) -> None:
        self._raw = raw
        self.calls = 0

    def parse(self, xml_bytes: bytes, source_hash: str) -> RawCfd:
        self.calls += 1
        return self._raw


def _record(uuid: Uuid) -> DocumentRecord:
    """The stored projection of one archived XML (§4), enough for the seam to re-read it."""
    return DocumentRecord(
        uuid=uuid,
        contributor_rfc=CONTRIBUTOR,
        perspective=Perspective.EMITIDO,
        tipo="I",
        version="4.0",
        source_hash=SOURCE_HASH,
        emisor_rfc=EMISOR,
        first_seen_at=WHEN,
        last_seen_at=WHEN,
    )


def _note(original: Uuid | None = None, **overrides: object) -> FiscalDocument:
    """An `E` comprobante naming ``original`` under TipoRelacion 01, and nothing else."""
    relacion = (CfdiRelacionados("01", (original,)),) if original is not None else ()
    return replace(_document(tipo="E", **overrides), cfdi_relacionados=relacion)


def _note_harness(
    *,
    documents: _Documents | None = None,
    reader: _Xml | None = None,
    parser: _Parser | None = None,
) -> tuple[ExecuteAccountingUseCase, InMemoryJournalEntryStore]:
    """The stage wired with the engine's real propose/validator and the three ports."""
    provider = _Provider()
    store = InMemoryJournalEntryStore()
    use_case = ExecuteAccountingUseCase(
        mapping=provider,
        validator=PostingEligibilityValidator(provider, supported_rules=SUPPORTED_RULES),
        store=store,
        clock=_Clock(),
        documents=documents,
        xml_reader=reader,
        parser=parser,
    )
    return use_case, store


def test_a32_a_credit_note_reads_its_original_through_the_three_ports() -> None:
    """A32 §8a/egreso-cash-basis: MetodoPago/Total come from the archive, `posted` from the ledger.

    The note states one `01` UUID and nothing about the document it names, so which of
    §8a/egreso-cash-basis's four rows books it is decided by a file the note does not contain.
    The stage resolves that file through the same three ports M2.8 uses and carries the answer as
    `related_documents`, so the rule proposes the mirror of §8/rule-4-1 with the evidence flag
    this slice cannot clear.

    """
    documents = _Documents({ORIGINAL: _record(ORIGINAL)})
    reader = _Xml({ORIGINAL.value: b"cfdi/"})
    parser = _Parser(_raw(metodo_pago="PUE"))
    use_case, store = _note_harness(documents=documents, reader=reader, parser=parser)
    store.append(_posted_original())

    result = use_case.execute(
        _processed(_note(ORIGINAL), perspective=Perspective.EMITIDO),
        contributor_rfc=CONTRIBUTOR,
    )

    assert (documents.asked, reader.reads, parser.calls) == ([ORIGINAL], [ORIGINAL.value], 1)
    assert result.decision.entry is not None, result.decision.review_flags
    assert [flag.flag_type for flag in result.decision.review_flags] == [
        ReviewFlagType.EGRESO_IVA_EVIDENCE_MISSING
    ]
    assert result.decision.posting_state is PostingState.PROPOSED
    entry = _entry(result.decision)
    assert entry.rule_id == "4.6"
    assert entry.is_balanced()
    assert (
        result.record is not None
    )  # a PROPOSED decision is still the audit evidence (§8/posting-state-vs-review-state)
    assert documents.asked == [ORIGINAL]
    assert reader.reads == [ORIGINAL.value]
    assert parser.calls == 1


def test_a33_an_unwired_original_is_a_review_not_a_crash() -> None:
    """A33 §8a/egreso-cash-basis: with no ports wired the method is unknown, so no row is
    selected."""
    use_case, _ = _note_harness()

    result = use_case.execute(
        _processed(_note(ORIGINAL), perspective=Perspective.EMITIDO),
        contributor_rfc=CONTRIBUTOR,
    )

    assert [flag.flag_type for flag in result.decision.review_flags] == [
        ReviewFlagType.MISSING_SOURCE_FIELD
    ]
    assert result.decision.entry is None  # no rule says how the note books, so nothing is keyed
    assert result.decision.posting_state is PostingState.PROPOSED
