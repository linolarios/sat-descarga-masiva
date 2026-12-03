"""M5: the month's DIOT draft — one row per vendor, from the RECIBIDO ledger (§9).

The source is the ledger, not XML, so every case here builds postings: two vendors, a credit
note, a purchase whose IVA the ledger cannot classify, an IEPS receipt, and a month with
nothing received. Two decisions are pinned besides: the obligation comes from the persisted
`ContributorProfile` (§7a), and a draft is written only when the layout gate lets it through.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from sat_descarga_masiva.application.use_cases.generate_diot import DiotOutcome, GenerateDiotUseCase
from sat_descarga_masiva.contabilidad.journal import (
    JournalEntryRecord,
    JournalLineRecord,
    LineSide,
    PostingState,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.diot.obligation import DiotObligation, diot_obligation
from sat_descarga_masiva.diot.profiles.diot_2025 import DIOT_2025
from sat_descarga_masiva.diot.projection import DiotRow, project_month
from sat_descarga_masiva.diot.validation import DiotFindingCode, reconcile
from sat_descarga_masiva.domain.model.contributor import (
    ContributorProfile,
    ContributorProfileRecord,
    ObligacionFiscal,
    PersonaTipo,
    RegimenFiscal,
    SituacionFiscal,
)
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.infrastructure.output.filesystem_output import FilesystemOutputSink
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryDocumentRepository,
    InMemoryJournalEntryStore,
    InMemoryLedgerQuery,
)

CLIENT = Rfc("AAA010101AAA")
VENDOR_A = Rfc("BBB010101BBB")
VENDOR_B = Rfc("CCC010101CCC")
HASH = "c" * 64
PERIOD = "2025-05"

#: Explicitly synthetic: a profile variant for the encoder path, labelled in its own source.
TEST_ONLY = replace(
    DIOT_2025,
    source_document="TEST-ONLY synthetic layout (never SAT-conformant): encoder tests only",
)
ENTRY_DATE = date(2025, 5, 20)
RECORDED = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)

PURCHASE_A = Uuid("333E4567-E89B-12D3-A456-000000000001")
PURCHASE_B = Uuid("333E4567-E89B-12D3-A456-000000000002")
CREDIT_NOTE = Uuid("333E4567-E89B-12D3-A456-000000000003")
EXEMPT = Uuid("333E4567-E89B-12D3-A456-000000000004")
WITH_IEPS = Uuid("333E4567-E89B-12D3-A456-000000000005")
ISSUED = Uuid("333E4567-E89B-12D3-A456-000000000006")


def _line(role: AccountRole, side: LineSide, amount: str, ordinal: int) -> JournalLineRecord:
    return JournalLineRecord(
        account_role=role,
        line_key=f"line{ordinal}",
        ordinal=ordinal,
        side=side,
        amount=NormalizedAmount(Decimal(amount)),
        resolved_account="000-000",
    )


def _entry(
    uuid: Uuid, lines: tuple[JournalLineRecord, ...], *, rule_id: str = "4.3"
) -> JournalEntryRecord:
    return JournalEntryRecord(
        entry_key=f"{CLIENT.value}|{uuid.value}|{rule_id}|1",
        contributor_rfc=CLIENT,
        source_uuid=uuid,
        source_hash=HASH,
        rule_id=rule_id,
        rule_version="1",
        mapping_version="2026.01",
        policy_version="2",
        posting_state=PostingState.POSTED,
        entry_date=ENTRY_DATE,
        recorded_at=RECORDED,
        lines=lines,
    )


def _document(
    uuid: Uuid, vendor: Rfc, *, tipo: str = "I", perspective: Perspective = Perspective.RECIBIDO
) -> DocumentRecord:
    return DocumentRecord(
        uuid=uuid,
        contributor_rfc=CLIENT,
        perspective=perspective,
        tipo=tipo,
        version="4.0",
        source_hash=HASH,
        emisor_rfc=vendor if perspective is Perspective.RECIBIDO else CLIENT,
        receptor_rfc=CLIENT if perspective is Perspective.RECIBIDO else vendor,
        first_seen_at=RECORDED,
        last_seen_at=RECORDED,
    )


def _purchase(
    uuid: Uuid, *, base: str, iva: str | None, retention: str | None = None
) -> JournalEntryRecord:
    lines = [_line(AccountRole.GASTO, LineSide.DEBE, base, 0)]
    total = Decimal(base)
    if iva is not None:
        lines.append(_line(AccountRole.IVA_ACRED_PAGADO, LineSide.DEBE, iva, 1))
        total += Decimal(iva)
    if retention is not None:
        lines.append(_line(AccountRole.RETENCION_IVA_POR_PAGAR, LineSide.HABER, retention, 2))
        total -= Decimal(retention)
    lines.append(_line(AccountRole.CLEARING, LineSide.HABER, str(total), len(lines)))
    return _entry(uuid, tuple(lines))


def _entry_with_ieps(uuid: Uuid) -> JournalEntryRecord:
    return _entry(
        uuid,
        (
            _line(AccountRole.GASTO, LineSide.DEBE, "100.00", 0),
            _line(AccountRole.IEPS_TRASLADADO, LineSide.DEBE, "8.00", 1),
            _line(AccountRole.CLEARING, LineSide.HABER, "108.00", 2),
        ),
    )


def _credit_note(uuid: Uuid) -> JournalEntryRecord:
    return _entry(
        uuid,
        (
            _line(AccountRole.CLEARING, LineSide.DEBE, "58.00", 0),
            _line(AccountRole.GASTO, LineSide.HABER, "50.00", 1),
            _line(AccountRole.IVA_ACRED_PAGADO, LineSide.HABER, "8.00", 2),
        ),
        rule_id="4.9",
    )


def _issue(uuid: Uuid) -> JournalEntryRecord:
    return _entry(
        uuid,
        (
            _line(AccountRole.CLEARING, LineSide.DEBE, "116.00", 0),
            _line(AccountRole.INGRESOS, LineSide.HABER, "100.00", 1),
            _line(AccountRole.IVA_TRASLADADO_COBRADO, LineSide.HABER, "16.00", 2),
        ),
        rule_id="4.1",
    )


def _documents() -> tuple[DocumentRecord, ...]:
    return (
        _document(PURCHASE_A, VENDOR_A),
        _document(PURCHASE_B, VENDOR_B),
        _document(CREDIT_NOTE, VENDOR_A, tipo="E"),
        _document(EXEMPT, VENDOR_B),
        _document(WITH_IEPS, VENDOR_A),
        _document(ISSUED, VENDOR_B, perspective=Perspective.EMITIDO),
    )


def _entries() -> tuple[JournalEntryRecord, ...]:
    return (
        _purchase(PURCHASE_A, base="100.00", iva="16.00"),
        _purchase(PURCHASE_B, base="200.00", iva="32.00", retention="4.00"),
        _credit_note(CREDIT_NOTE),
        _purchase(EXEMPT, base="300.00", iva=None),
        _entry_with_ieps(WITH_IEPS),
        _issue(ISSUED),
    )


def _projection() -> object:
    return project_month(
        period=PERIOD, client_rfc=CLIENT, entries=_entries(), documents=_documents()
    )


# --- the draft --------------------------------------------------------------------------


def test_one_row_per_vendor_and_only_from_the_received_side() -> None:
    projection = _projection()

    assert [row.vendor_rfc for row in projection.rows] == [VENDOR_A.value, VENDOR_B.value]
    # the issued invoice contributed no DIOT row: this report is about IVA paid to vendors
    assert all(row.vendor_rfc != CLIENT.value for row in projection.rows)


def test_the_amounts_are_keyed_by_the_layout_field_they_will_be_written_to() -> None:
    vendor_a = _projection().rows[0]

    # gross purchases 100.00 + 100.00, credit note 50.00 reversed: valor and devoluciones apart
    assert vendor_a.amount("tasa16_total") == Decimal("200.00")
    # 100.00 of the plain purchase + 100.00 of the IEPS one: the draft prints the month
    assert vendor_a.amount("tasa16_devoluciones") == Decimal("50.00")
    assert vendor_a.amount("tasa16_acred_exclusiva") == Decimal("8.00")  # 16.00 - 8.00
    assert vendor_a.documents == 3


def test_a_withholding_is_a_credit_on_the_payable_role() -> None:
    vendor_b = _projection().rows[1]

    assert vendor_b.amount("iva_retenido") == Decimal("4.00")


def test_a_credit_note_adjusts_its_own_period_and_says_so() -> None:
    findings = {(finding.code, finding.subject) for finding in _projection().findings}

    assert (DiotFindingCode.CREDIT_NOTE_IN_PERIOD.value, VENDOR_A.value) in findings
    detail = " ".join(
        finding.detail
        for finding in _projection().findings
        if finding.code == DiotFindingCode.CREDIT_NOTE_IN_PERIOD.value
    )
    assert "prior-period" in detail  # §9 ⚠: nothing was relocated


def test_a_base_with_no_creditable_iva_cannot_be_classified_from_the_ledger() -> None:
    findings = {(finding.code, finding.subject) for finding in _projection().findings}

    assert (DiotFindingCode.CLASSIFICATION_UNRESOLVED.value, VENDOR_B.value) in findings


def test_ieps_is_reported_because_the_layout_has_no_field_for_it() -> None:
    findings = {(finding.code, finding.subject) for finding in _projection().findings}

    assert (DiotFindingCode.IEPS_NOT_REPRESENTABLE.value, VENDOR_A.value) in findings


def test_a_month_with_nothing_received_is_a_real_answer() -> None:
    projection = project_month(period=PERIOD, client_rfc=CLIENT, entries=(), documents=())

    assert projection.is_empty is True
    assert [finding.code for finding in projection.findings] == [
        DiotFindingCode.NO_RECEIVED_FACTS.value
    ]


def test_a_month_whose_posted_facts_are_all_outside_scope_says_so_differently() -> None:
    """An issued invoice is a POSTED fact, and it is still not a DIOT row (§9)."""
    projection = project_month(
        period=PERIOD,
        client_rfc=CLIENT,
        entries=(_issue(ISSUED),),
        documents=(_document(ISSUED, VENDOR_B, perspective=Perspective.EMITIDO),),
    )

    assert projection.is_empty is True
    assert [finding.code for finding in projection.findings] == [
        DiotFindingCode.NO_ELIGIBLE_FACTS.value
    ]


def test_a_row_is_a_national_third_party_with_its_manifiesto_set() -> None:
    """The identification block the projection *can* state, stated from the catalogs (§3.1)."""
    row = _projection().rows[0]

    assert row.tipo_tercero == "04"
    assert row.tipo_operacion is None  # the profile's declared code is applied at encode time
    assert row.manifiesto == "01"  # effects were given: only POSTED facts are projected
    assert (row.num_id_fiscal, row.nombre_extranjero, row.pais) == ("", "", "")
    assert row.lugar_jurisdiccion == ""


def test_a_float_amount_can_never_enter_a_diot_row() -> None:
    with pytest.raises(ValueError, match="never a float"):
        DiotRow(vendor_rfc=VENDOR_A.value, amounts={"tasa16_total": 100.0})  # type: ignore[dict-item]


def test_the_reconciliation_compares_the_draft_with_the_ledger_s_own_totals() -> None:
    from sat_descarga_masiva.diot.validation import draft_totals, ledger_totals

    entries = _entries()
    row_totals = draft_totals([row.amounts for row in _projection().rows])
    assert reconcile(printed=row_totals, ledger=ledger_totals(entries)) == ()

    # a projection that printed a different figure than the ledger holds is a defect, and the
    # reconciliation names both numbers (§9)
    tampered = dict(row_totals)
    tampered["tasa16_acred_exclusiva"] += Decimal("1")
    findings = reconcile(printed=tampered, ledger=ledger_totals(entries))
    assert [finding.code for finding in findings] == [DiotFindingCode.LEDGER_MISMATCH.value]


# --- the obligation (§9/§7a) -------------------------------------------------------------


def _profile(*obligations: ObligacionFiscal) -> ContributorProfileRecord:
    return ContributorProfileRecord(
        profile=ContributorProfile(
            rfc=CLIENT,
            nombre="CLIENTE DEMO",
            persona_tipo=PersonaTipo.MORAL,
            regimen_fiscal=RegimenFiscal("601", "General de Personas Morales"),
            situacion_fiscal=SituacionFiscal.ACTIVO,
            obligaciones=obligations,
        ),
        csf_hash=HASH,
        csf_obtained_at=RECORDED,
        profile_version=1,
        recorded_at=RECORDED,
    )


DIOT_OBLIGATION = ObligacionFiscal("30", "Informativas - Operaciones con terceros (DIOT)")
OTHER_OBLIGATION = ObligacionFiscal("1", "ISR - Pago provisional mensual")


def test_no_profile_means_the_obligation_is_undetermined_not_absent() -> None:
    assert diot_obligation(None) is DiotObligation.UNDETERMINED


def test_the_constancia_s_own_words_establish_the_obligation() -> None:
    assert diot_obligation(_profile(DIOT_OBLIGATION)) is DiotObligation.OBLIGATED


def test_an_installation_may_recognise_the_obligation_by_code() -> None:
    assert (
        diot_obligation(_profile(ObligacionFiscal("DIOT", "x")), codes=frozenset({"DIOT"}))
        is DiotObligation.OBLIGATED
    )


def test_a_profile_whose_obligations_exclude_the_diot_is_not_obligated() -> None:
    assert diot_obligation(_profile(OTHER_OBLIGATION)) is DiotObligation.NOT_OBLIGATED


def test_a_profile_with_no_obligations_proves_nothing() -> None:
    assert diot_obligation(_profile()) is DiotObligation.UNDETERMINED


# --- the use case ------------------------------------------------------------------------


def _use_case(tmp_path: Path, obligation: DiotObligation) -> GenerateDiotUseCase:
    """The real generator over real in-memory stores, with the obligation stated."""
    journal = InMemoryJournalEntryStore()
    documents = InMemoryDocumentRepository()
    for entry in _entries():
        journal.append(entry)
    for document in _documents():
        documents.save(document)
    return GenerateDiotUseCase(
        ledger=InMemoryLedgerQuery(journal, documents),
        profile=DIOT_2025,
        sink=FilesystemOutputSink(tmp_path),
        obligation=lambda client_rfc: obligation,
    )


def test_an_unverified_layout_emits_no_file_and_the_reasons_are_returned(tmp_path: Path) -> None:
    journal = InMemoryJournalEntryStore()
    documents = InMemoryDocumentRepository()
    for entry in _entries():
        journal.append(entry)
    for document in _documents():
        documents.save(document)
    use_case = GenerateDiotUseCase(
        ledger=InMemoryLedgerQuery(journal, documents),
        profile=replace(DIOT_2025, specification_verified=False),
        sink=FilesystemOutputSink(tmp_path),
        obligation=lambda client_rfc: DiotObligation.OBLIGATED,
    )

    result = use_case.execute(client_rfc=CLIENT, period=PERIOD)

    assert result.emitted is False
    assert result.written_as is None
    assert result.outcome is DiotOutcome.REFUSED
    assert list(tmp_path.iterdir()) == []
    assert "diot_profile_unverified" in {finding.code for finding in result.refusals}
    # the draft itself was still produced, so a human can read what *would* be filed
    assert len(result.projection.rows) == 2


def test_an_undetermined_obligation_emits_no_file(tmp_path: Path) -> None:
    result = _use_case(tmp_path, DiotObligation.UNDETERMINED).execute(
        client_rfc=CLIENT, period=PERIOD
    )

    assert result.emitted is False
    assert result.outcome is DiotOutcome.OBLIGATION_UNDETERMINED
    assert [finding.code for finding in result.refusals] == [
        DiotFindingCode.OBLIGATION_UNDETERMINED.value
    ]


def test_a_client_that_does_not_file_a_diot_gets_no_draft(tmp_path: Path) -> None:
    result = _use_case(tmp_path, DiotObligation.NOT_OBLIGATED).execute(
        client_rfc=CLIENT, period=PERIOD
    )

    assert result.emitted is False
    assert result.outcome is DiotOutcome.NOT_OBLIGATED
    assert [finding.code for finding in result.refusals] == [DiotFindingCode.NOT_OBLIGATED.value]


def test_a_month_it_cannot_classify_is_refused_rather_than_guessed(tmp_path: Path) -> None:
    """§9: a base nobody can place in a block means *review*, and no file is emitted."""
    result = _use_case(tmp_path, DiotObligation.OBLIGATED).execute(client_rfc=CLIENT, period=PERIOD)

    assert result.outcome is DiotOutcome.REFUSED
    assert result.emitted is False
    assert list(tmp_path.iterdir()) == []
    codes = {finding.code for finding in result.refusals}
    assert DiotFindingCode.CLASSIFICATION_UNRESOLVED.value in codes
    assert DiotFindingCode.IEPS_NOT_REPRESENTABLE.value in codes
    # the same condition is reported once, not twice, in the run's findings
    assert len(result.findings) == len({(f.code, f.subject) for f in result.findings})


def test_an_obligated_month_with_nothing_to_declare_is_sin_operaciones(tmp_path: Path) -> None:
    """§9: "sin operaciones" is a platform declaration — no file, and no invented zero row."""
    journal = InMemoryJournalEntryStore()
    documents = InMemoryDocumentRepository()
    use_case = GenerateDiotUseCase(
        ledger=InMemoryLedgerQuery(journal, documents),
        profile=DIOT_2025,
        sink=FilesystemOutputSink(tmp_path),
        obligation=lambda client_rfc: DiotObligation.OBLIGATED,
    )

    result = use_case.execute(client_rfc=CLIENT, period=PERIOD)

    assert result.outcome is DiotOutcome.NO_OPERATIONS
    assert result.emitted is False
    assert result.projection.rows == ()
    assert list(tmp_path.iterdir()) == []
    assert DiotFindingCode.SIN_OPERACIONES.value in {f.code for f in result.refusals}
    detail = " ".join(finding.detail for finding in result.refusals)
    assert "sin operaciones" in detail and "SAT platform" in detail


def test_a_verified_layout_writes_the_named_file(tmp_path: Path) -> None:
    """The encoder's whole path, through the production profile."""
    journal = InMemoryJournalEntryStore()
    documents = InMemoryDocumentRepository()
    journal.append(_purchase(PURCHASE_A, base="100.00", iva="16.00"))
    documents.save(_document(PURCHASE_A, VENDOR_A))
    use_case = GenerateDiotUseCase(
        ledger=InMemoryLedgerQuery(journal, documents),
        profile=DIOT_2025,
        sink=FilesystemOutputSink(tmp_path),
        obligation=lambda client_rfc: DiotObligation.OBLIGATED,
    )

    result = use_case.execute(client_rfc=CLIENT, period=PERIOD)

    assert result.emitted is True
    assert result.outcome is DiotOutcome.FILE_WRITTEN
    assert result.written_as == "AAA010101AAA_DIOT_202505.txt"
    content = (tmp_path / result.written_as).read_bytes()
    assert content.decode("utf-8").endswith("\n")
    assert len(content.decode("utf-8").rstrip("\n").split("|")) == 54
    assert content.decode("utf-8").split("|")[2] == VENDOR_A.value
    assert content.decode("utf-8").split("|")[0] == "04"
    assert content.decode("utf-8").split("|")[1] == "85"
    assert content.decode("utf-8").rstrip("\n").split("|")[53] == "01"
    assert result.findings == ()
