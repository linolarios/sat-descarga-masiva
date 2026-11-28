"""M3 step E2: rule 4.7 — a credit note over a PPD original, issued (§8a/egreso-cash-basis).

A credit note over a PPD original reverses §8/rule-4-2 (4.2): the revenue comes back as a debit,
the IVA that was never collected moves out of `IVA_TRASLADADO_NO_COBRADO`, and the receivable
`CLIENTES` is credited. Nothing about the note's own `MetodoPago` is read — a note is not paid.

The original was PPD, so what the note reverses depends on payments and REPs this engine cannot
read yet: every entry carries `EGRESO_PAYMENT_HISTORY_UNAVAILABLE` and stays `PROPOSED`, with
complete and balanced legs.
"""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from sat_descarga_masiva.contabilidad.journal import LineSide, PostingState
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.contabilidad.rules.contract import (
    PostingContext,
    RelatedDocument,
    ReviewRequest,
)
from sat_descarga_masiva.contabilidad.rules.credit_notes import (
    RULE_4_7,
    RULE_4_7_VERSION,
    rule_4_7,
)
from sat_descarga_masiva.contabilidad.rules.posting import SUPPORTED_RULES, propose
from sat_descarga_masiva.contabilidad.validator import PostingEligibilityValidator
from sat_descarga_masiva.domain.model.fiscal_document import (
    FiscalDocument,
    FiscalDocumentStatus,
)
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.raw_cfd import (
    RawCfd,
    RawCfdiRelacionados,
    RawConcepto,
    RawImpuestos,
    RawTraslado,
)
from sat_descarga_masiva.domain.model.review import ReviewFlagType
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.fiscal.parse import build_fiscal_document
from sat_descarga_masiva.infrastructure.mapping.yaml_mapping import YamlMappingProvider

_FIXTURES = Path(__file__).parent.parent / "fixtures"
_MAPPINGS = _FIXTURES / "mappings"
_SOURCE_HASH = "b" * 64
CONTRIBUTOR = Rfc("AAA010101AAA")
RECEPTOR = Rfc("BBB010101BBB")
NOTE_UUID = "9e80345d-917f-40bb-a98f-4a73939353c5"
ORIGINAL_UUID = Uuid("ae80345d-917f-40bb-a98f-4a73939353c5")
PUE = "PUE"
PPD = "PPD"


def _money(text: str) -> NormalizedAmount:
    return NormalizedAmount(Decimal(text))


def _raw(**overrides: object) -> RawCfd:
    """A coherent MXN `E` note naming one original, as *source* facts."""
    base: dict[str, object] = {
        "tipo": "E",
        "version": "4.0",
        "moneda": "MXN",
        "tipo_cambio": None,
        "emisor_rfc": CONTRIBUTOR.value,
        "receptor_rfc": RECEPTOR.value,
        "conceptos": (RawConcepto("01010101", "1", "100.00", "100.00", None),),
        "impuestos": RawImpuestos(
            traslados=(RawTraslado("002", "Tasa", "0.16", "16.00", "100.00"),),
            total_traslados="16.00",
        ),
        "total": "116.00",
        "uuid": NOTE_UUID,
        "subtotal": "100.00",
        "fecha": "2026-02-15T12:00:00+00:00",
        "metodo_pago": None,
        "cfdi_relacionados": (RawCfdiRelacionados("01", (ORIGINAL_UUID.value,)),),
    }
    base.update(overrides)
    return RawCfd(**base)  # type: ignore[arg-type]


def _document(**overrides: object) -> FiscalDocument:
    result = build_fiscal_document(_raw(**overrides), _SOURCE_HASH)
    assert result.document is not None
    return result.document


def _original(**overrides: object) -> RelatedDocument:
    """The resolved original the note names: PPD and `POSTED` unless a test says otherwise."""
    values: dict[str, object] = {
        "uuid": ORIGINAL_UUID,
        "tipo_relacion": "01",
        "metodo_pago": PPD,
        "total": _money("116.00"),
        "posted": True,
        "moneda": "MXN",
    }
    values.update(overrides)
    return RelatedDocument(**values)  # type: ignore[arg-type]


def _context(
    document: FiscalDocument | None = None,
    *,
    original: RelatedDocument | None = None,
    perspective: Perspective = Perspective.EMITIDO,
) -> PostingContext:
    return PostingContext(
        contributor_rfc=CONTRIBUTOR,
        document=document if document is not None else _document(),
        perspective=perspective,
        related_documents=(original if original is not None else _original(),),
    )


def _refused(proposal: object) -> ReviewRequest:
    assert isinstance(proposal, ReviewRequest), proposal
    return proposal


def _flag_types(review: ReviewRequest) -> list[ReviewFlagType]:
    return [flag.flag_type for flag in review.flags]


def _legs(review: ReviewRequest) -> list[tuple[AccountRole, LineSide, str]]:
    entry = review.entry
    assert entry is not None
    return [(line.account_role, line.side, str(line.amount.amount)) for line in entry.lines]


# --- the golden reversal (§8a/egreso-cash-basis)
# -------------------------------------------------------


def test_rule_4_7_reverses_the_issued_ppd_entry() -> None:
    """§8a/egreso-cash-basis: `DR Ingresos=base · DR IVA No Cobrado=IVA · CR Clientes=Total` —
    4.2 mirrored."""
    review = _refused(rule_4_7(_context()))
    assert _legs(review) == [
        (AccountRole.CLIENTES, LineSide.HABER, "116.00"),
        (AccountRole.INGRESOS, LineSide.DEBE, "100.00"),
        (AccountRole.IVA_TRASLADADO_NO_COBRADO, LineSide.DEBE, "16.00"),
    ]
    entry = review.entry
    assert entry is not None
    assert entry.is_balanced()
    assert entry.rule_id == RULE_4_7
    assert entry.rule_version == RULE_4_7_VERSION
    assert entry.posting_state is PostingState.PROPOSED


def test_the_entry_names_the_evidence_it_cannot_observe() -> None:
    """§8a/egreso-cash-basis: PPD payments and REPs are in no read model, so the entry must not
    post."""
    review = _refused(rule_4_7(_context()))
    assert _flag_types(review) == [ReviewFlagType.EGRESO_PAYMENT_HISTORY_UNAVAILABLE]


def test_the_reversal_presumes_nothing_paid() -> None:
    """§8/assumed-pue: 4.2 presumes nothing, so its mirror books no `ASSUMED_PUE` and no
    clearing."""
    review = _refused(rule_4_7(_context()))
    entry = review.entry
    assert entry is not None
    assert entry.assumptions == ()
    assert AccountRole.CLEARING not in {line.account_role for line in entry.lines}


def test_the_line_keys_stay_structural() -> None:
    """§8/idempotency-fingerprint: total/base/iva identify the legs; the evidence flag is not
    part of a key."""
    review = _refused(rule_4_7(_context()))
    entry = review.entry
    assert entry is not None
    assert [line.line_key for line in entry.lines] == ["total", "base", "iva"]


def test_an_exempt_note_books_no_iva_leg() -> None:
    """An exempt note reverses no IVA, so it books no IVA leg."""
    document = _document(
        impuestos=RawImpuestos(traslados=(RawTraslado("002", "Exento", None, None, "100.00"),)),
        total="100.00",
    )
    review = _refused(rule_4_7(_context(document)))
    assert _legs(review) == [
        (AccountRole.CLIENTES, LineSide.HABER, "100.00"),
        (AccountRole.INGRESOS, LineSide.DEBE, "100.00"),
    ]


def test_the_entry_carries_the_notes_own_provenance() -> None:
    """§8/ledger-fact-invariant + §8/idempotency-fingerprint + §8a/fiscal-document-fecha: keyed
    and dated by the note, never by the original."""
    document = _document()
    review = _refused(rule_4_7(_context(document)))
    entry = review.entry
    assert entry is not None
    assert entry.contributor_rfc == CONTRIBUTOR
    assert entry.source_uuid == document.source_uuid
    assert entry.source_hash == document.source_hash
    assert entry.entry_date == document.fecha


# --- the original is the selector ---------------------------------------------------------


def test_a_pue_note_over_a_ppd_original_is_still_rule_4_7s() -> None:
    """§8a/egreso-cash-basis: the note's own method is ignored; the original's PPD selects this
    row."""
    review = _refused(rule_4_7(_context(_document(metodo_pago=PUE))))
    assert _legs(review)[0] == (AccountRole.CLIENTES, LineSide.HABER, "116.00")


def test_a_pue_original_is_not_rule_4_7s() -> None:
    """§8a/egreso-cash-basis: a PUE original is 4.6's row, not this one."""
    review = _refused(rule_4_7(_context(original=_original(metodo_pago=PUE))))
    assert _flag_types(review) == [ReviewFlagType.UNSUPPORTED_RULE]
    entry = review.entry
    assert entry is not None and entry.lines == ()


def test_a_received_note_is_not_rule_4_7s() -> None:
    """The side selects too: a received note over a PPD original is 4.9's."""
    review = _refused(rule_4_7(_context(perspective=Perspective.RECIBIDO)))
    assert _flag_types(review) == [ReviewFlagType.UNSUPPORTED_RULE]


# --- the evidence gates -------------------------------------------------------------------


def test_an_unposted_original_is_recorded_and_refused() -> None:
    """§8/rule-contract: a note cannot reverse a receivable the ledger never held."""
    review = _refused(rule_4_7(_context(original=_original(posted=False))))
    assert _flag_types(review) == [ReviewFlagType.EGRESO_ORIGINAL_NOT_POSTED]
    entry = review.entry
    assert entry is not None and entry.lines == ()


def test_a_note_that_exceeds_its_original_is_refused() -> None:
    """§8a/egreso-cash-basis: the original's Total caps a single note; more would overstate the
    reversal."""
    review = _refused(rule_4_7(_context(original=_original(total=_money("115.00")))))
    assert _flag_types(review) == [ReviewFlagType.EGRESO_EXCEEDS_ORIGINAL]
    entry = review.entry
    assert entry is not None and entry.lines == ()


def test_an_original_without_a_total_is_reviewed() -> None:
    """The cap cannot be presumed: an unreadable Total is a precondition, not a zero."""
    review = _refused(rule_4_7(_context(original=_original(total=None))))
    assert _flag_types(review) == [ReviewFlagType.MISSING_SOURCE_FIELD]


def test_a_note_in_another_currency_is_not_valued() -> None:
    """§8/fx-rate-port: no rate chain valued the note, so its reversal would be a conversion."""
    document = replace(_document(), moneda="USD")
    review = _refused(rule_4_7(_context(document)))
    assert _flag_types(review) == [ReviewFlagType.AMBIGUOUS_FX]


# --- the whole seam (§12's golden path) ---------------------------------------------------


def test_the_registry_contains_rule_4_7_at_its_version() -> None:
    """§8/posting-eligibility-gate's supported rule: the validator is wired with this row's id
    and version."""
    assert SUPPORTED_RULES[RULE_4_7] == RULE_4_7_VERSION


def test_the_selector_finds_rule_4_7_for_a_ppd_original() -> None:
    """§8/skipped-vs-needs-review: the credit-note rows claim an `E` note by the original's
    method."""
    review = _refused(propose(_context()))
    entry = review.entry
    assert entry is not None
    assert entry.rule_id == RULE_4_7


def test_the_reversal_reaches_the_validator_and_stays_proposed() -> None:
    """Source facts → rule → validator: complete legs, but the missing history keeps it open."""
    document = replace(_document(), status=FiscalDocumentStatus.VIGENTE)
    context = _context(document)
    decision = PostingEligibilityValidator(
        YamlMappingProvider(_MAPPINGS), supported_rules=SUPPORTED_RULES
    ).decide(context, propose(context))
    assert decision.posting_state is PostingState.PROPOSED
    assert ReviewFlagType.EGRESO_PAYMENT_HISTORY_UNAVAILABLE in [
        flag.flag_type for flag in decision.review_flags
    ]
    entry = decision.entry
    assert entry is not None and entry.is_balanced()
    assert {line.account_role for line in entry.lines} == {
        AccountRole.CLIENTES,
        AccountRole.INGRESOS,
        AccountRole.IVA_TRASLADADO_NO_COBRADO,
    }
