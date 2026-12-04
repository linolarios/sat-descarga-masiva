"""M4: §11 M4's nine sheets, projected from facts the ledger already decided.

The projection is pure, so these tests hand it exactly what a store would: two RECIBIDO
vendors, one EMITIDO invoice, a refused entry, a skipped entry and a document that never
posted. What is asserted is the report's *reading* of §8 — only `POSTED` feeds the sub-ledgers
and the IVA summary, every leg prints the account it was posted to, and everything else is in
`Requiere_Revision` or `Catalogo_Sin_Asiento` where a human looks.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from sat_descarga_masiva.application.ports.accounting import AccountMapping
from sat_descarga_masiva.contabilidad.journal import (
    AccountingAssumption,
    JournalEntryRecord,
    JournalLineRecord,
    LineSide,
    PostingState,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.review import ReviewFlag, ReviewFlagType
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.export.projection import project_period
from sat_descarga_masiva.export.validation import ExportFindingCode
from sat_descarga_masiva.export.workbook import SHEETS, Row

CLIENT = Rfc("AAA010101AAA")
VENDOR_A = Rfc("BBB010101BBB")
VENDOR_B = Rfc("CCC010101CCC")
HASH = "c" * 64
PERIOD = "2024-05"
ENTRY_DATE = date(2024, 5, 15)
RECORDED = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)

ACCOUNTS = {
    AccountRole.GASTO: "601-001",
    AccountRole.PROVEEDORES: "201-001",
    AccountRole.CLEARING: "102-099",
    AccountRole.INGRESOS: "401-001",
    AccountRole.IVA_ACRED_PAGADO: "118-001",
    AccountRole.IVA_ACRED_PENDIENTE: "119-001",
    AccountRole.IVA_TRASLADADO_COBRADO: "208-001",
}
MAPPING = AccountMapping(mapping_version="2026.01", accounts=ACCOUNTS)


def _uuid(last: str) -> Uuid:
    return Uuid(f"333E4567-E89B-12D3-A456-{int(last):012d}")


def _line(
    role: AccountRole, side: LineSide, amount: str, ordinal: int, key: str
) -> JournalLineRecord:
    return JournalLineRecord(
        account_role=role,
        line_key=key,
        ordinal=ordinal,
        side=side,
        amount=NormalizedAmount(Decimal(amount)),
        resolved_account=ACCOUNTS[role],
    )


def _entry(
    uuid: Uuid,
    lines: tuple[JournalLineRecord, ...],
    *,
    rule_id: str = "4.3",
    state: PostingState = PostingState.POSTED,
    assumptions: tuple[AccountingAssumption, ...] = (),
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
        posting_state=state,
        entry_date=ENTRY_DATE,
        recorded_at=RECORDED,
        assumptions=assumptions,
        lines=lines,
    )


def _document(
    uuid: Uuid,
    *,
    perspective: Perspective,
    counterparty: Rfc,
    fecha: date | None = date(2024, 5, 15),
) -> DocumentRecord:
    return DocumentRecord(
        uuid=uuid,
        contributor_rfc=CLIENT,
        perspective=perspective,
        tipo="I",
        version="4.0",
        source_hash=HASH,
        emisor_rfc=counterparty if perspective is Perspective.RECIBIDO else CLIENT,
        receptor_rfc=CLIENT if perspective is Perspective.RECIBIDO else counterparty,
        first_seen_at=RECORDED,
        last_seen_at=RECORDED,
        fecha=fecha,
    )


PURCHASE_A = _uuid("1")
PURCHASE_B = _uuid("2")
INVOICE = _uuid("3")
REFUSED = _uuid("4")
SKIPPED = _uuid("5")
UNBOOKED = _uuid("6")
MISSING = _uuid("7")
#: Unbooked too, but dated in April: the workbook may not list it (§11 M4 is one period).
PRIOR = _uuid("8")
PRIOR_PERIOD = "2024-04"
#: Archived, unbooked and undatable: it belongs to no period, so no workbook may list it.
UNDATED = _uuid("9")


def _entries() -> tuple[JournalEntryRecord, ...]:
    return (
        _entry(
            PURCHASE_A,
            (
                _line(AccountRole.GASTO, LineSide.DEBE, "100.00", 0, "base"),
                _line(AccountRole.IVA_ACRED_PAGADO, LineSide.DEBE, "16.00", 1, "iva"),
                _line(AccountRole.CLEARING, LineSide.HABER, "116.00", 2, "cash"),
            ),
            assumptions=(AccountingAssumption.ASSUMED_PUE,),
        ),
        _entry(
            PURCHASE_B,
            (
                _line(AccountRole.GASTO, LineSide.DEBE, "50.00", 0, "base"),
                _line(AccountRole.IVA_ACRED_PENDIENTE, LineSide.DEBE, "8.00", 1, "iva"),
                _line(AccountRole.PROVEEDORES, LineSide.HABER, "58.00", 2, "payable"),
            ),
            rule_id="4.4",
        ),
        _entry(
            INVOICE,
            (
                _line(AccountRole.CLEARING, LineSide.DEBE, "116.00", 0, "cash"),
                _line(AccountRole.INGRESOS, LineSide.HABER, "100.00", 1, "base"),
                _line(AccountRole.IVA_TRASLADADO_COBRADO, LineSide.HABER, "16.00", 2, "iva"),
            ),
            rule_id="4.1",
        ),
        _entry(
            REFUSED,
            (
                _line(AccountRole.GASTO, LineSide.DEBE, "70.00", 0, "base"),
                _line(AccountRole.IVA_ACRED_PAGADO, LineSide.DEBE, "11.20", 1, "iva"),
                _line(AccountRole.CLEARING, LineSide.HABER, "81.20", 2, "cash"),
            ),
            state=PostingState.PROPOSED,
        ),
        _entry(SKIPPED, (), rule_id="4.12", state=PostingState.SKIPPED),
    )


def _documents() -> tuple[DocumentRecord, ...]:
    return (
        _document(PURCHASE_A, perspective=Perspective.RECIBIDO, counterparty=VENDOR_A),
        _document(PURCHASE_B, perspective=Perspective.RECIBIDO, counterparty=VENDOR_B),
        _document(INVOICE, perspective=Perspective.EMITIDO, counterparty=VENDOR_A),
        _document(REFUSED, perspective=Perspective.RECIBIDO, counterparty=VENDOR_B),
        _document(SKIPPED, perspective=Perspective.RECIBIDO, counterparty=VENDOR_B),
        _document(UNBOOKED, perspective=Perspective.RECIBIDO, counterparty=VENDOR_A),
        _document(
            PRIOR,
            perspective=Perspective.RECIBIDO,
            counterparty=VENDOR_A,
            fecha=date(2024, 4, 20),
        ),
        _document(
            UNDATED,
            perspective=Perspective.RECIBIDO,
            counterparty=VENDOR_A,
            fecha=None,
        ),
    )


def _report() -> object:
    return project_period(
        period=PERIOD,
        client_rfc=CLIENT,
        entries=_entries(),
        documents=_documents(),
        mapping=MAPPING,
        review_flags={
            REFUSED.value: (ReviewFlag(ReviewFlagType.UNKNOWN_SOURCE_STATE, "unresolved"),),
            # A flag on another period's document: the workbook is one period (§11 M4).
            PRIOR.value: (ReviewFlag(ReviewFlagType.UNKNOWN_SOURCE_STATE, "unresolved"),),
            # …and one on a document with no period at all: nowhere to print it.
            UNDATED.value: (ReviewFlag(ReviewFlagType.UNKNOWN_SOURCE_STATE, "unresolved"),),
        },
    )


def test_the_workbook_is_the_nine_sheets_in_order() -> None:
    workbook = _report().workbook  # type: ignore[attr-defined]

    assert tuple(sheet.name for sheet in workbook.sheets) == SHEETS
    assert workbook.file_name == "AAA010101AAA_202405.xlsx"


def test_the_journal_sheet_prints_every_leg_of_every_state() -> None:
    sheet = _report().workbook.sheet("Asientos")  # type: ignore[attr-defined]

    # every leg, plus one row for the skip: a decision with no legs is still a decision
    assert len(sheet.rows) == sum(len(entry.lines) for entry in _entries()) + 1
    totals = dict(sheet.totals)
    # §8: only POSTED is an accounting fact, so the totals are the posted ones.
    assert totals == {"debe_posted": Decimal("290.00"), "haber_posted": Decimal("290.00")}
    states = {row.values[3] for row in sheet.rows}
    assert states == {"posted", "proposed", "skipped"}


def test_a_sub_ledger_prints_only_posted_facts_and_the_posting_time_account() -> None:
    sheet = _report().workbook.sheet("Auxiliar_Proveedores")  # type: ignore[attr-defined]

    vendors = {row.values[2] for row in sheet.rows}
    assert vendors == {VENDOR_A.value, VENDOR_B.value}
    accounts = {row.values[3] for row in sheet.rows}
    assert accounts == {"601-001", "118-001", "119-001", "201-001", "102-099"}
    # the refused entry's 70.00 + 11.20 are nowhere: they are not facts (§8/ledger-fact-invariant)
    assert Decimal("70.00") not in {row.values[5] for row in sheet.rows}


def test_the_client_sub_ledger_reads_the_emitido_side() -> None:
    sheet = _report().workbook.sheet("Auxiliar_Clientes")  # type: ignore[attr-defined]

    assert {row.values[2] for row in sheet.rows} == {VENDOR_A.value}
    assert {row.values[4] for row in sheet.rows} == {
        AccountRole.CLEARING.value,
        AccountRole.INGRESOS.value,
        AccountRole.IVA_TRASLADADO_COBRADO.value,
    }


def test_the_iva_summary_nets_each_tax_role() -> None:
    sheet = _report().workbook.sheet("Resumen_IVA")  # type: ignore[attr-defined]
    rows = {row.values[0]: row.values for row in sheet.rows}

    assert rows[AccountRole.IVA_ACRED_PAGADO.value][2] == Decimal("16.00")
    assert rows[AccountRole.IVA_ACRED_PENDIENTE.value][2] == Decimal("8.00")
    # a credit on the transferred side nets negative: this is not a debit-positive column
    assert rows[AccountRole.IVA_TRASLADADO_COBRADO.value][4] == Decimal("-16.00")
    totals = dict(sheet.totals)
    assert totals["neto_iva_trasladado"] == Decimal("-16.00")
    assert totals["neto_iva_acreditable"] == Decimal("24.00")


def test_the_catalog_lists_the_periods_unbooked_document_and_no_other_periods() -> None:
    """§11 M4's workbook is one client-period, so the catalog is one period's documents.

    Three documents were never booked — ``UNBOOKED`` (May), ``PRIOR`` (April) and ``UNDATED``
    (no date at all) — and only the May one may be listed. Without the other two this test would
    pass on a sheet that listed the whole archive.
    """
    sheet = _report().workbook.sheet("Catalogo_Sin_Asiento")  # type: ignore[attr-defined]

    listed = [row.values[0] for row in sheet.rows]
    assert listed == [UNBOOKED.value]
    assert PRIOR.value not in listed
    assert UNDATED.value not in listed
    # …while the *lookup* stays archive-wide: the counterparty of an entry may be resolved from
    # a document of another period, which is why `documents` is still handed in whole.
    assert PRIOR.value in {document.uuid.value for document in _documents()}


def test_review_state_is_where_a_human_looks() -> None:
    sheet = _report().workbook.sheet("Requiere_Revision")  # type: ignore[attr-defined]

    states = {row.values[2] for row in sheet.rows}
    assert states == {"proposed", "skipped", "open"}
    reasons = " ".join(str(row.values[5]) for row in sheet.rows)
    assert ReviewFlagType.UNKNOWN_SOURCE_STATE.value in reasons
    assert "4.12" in {row.values[4] for row in sheet.rows}
    # The all-states audit is intact, but scoped: flags on April's document and on a document
    # with no date are not printed in May's workbook; May's subjects still are.
    subjects = {row.values[0] for row in sheet.rows}
    assert PRIOR.value not in subjects
    assert UNDATED.value not in subjects
    assert REFUSED.value in subjects


def test_the_reconciliation_says_what_it_cannot_compute() -> None:
    sheet = _report().workbook.sheet("Reconciliacion")  # type: ignore[attr-defined]
    rows = {row.values[0]: row.values for row in sheet.rows}

    assert rows["suma_debe"][1] == Decimal("290.00")
    assert rows["suma_debe"][2] == "ok"
    # §8: opening balances are external input, so the report refuses to invent them
    assert rows["saldos_iniciales"][1] is None
    assert rows["saldos_iniciales"][2] == "not_computed"
    assert rows["conciliacion_bancaria"][2] == "not_computed"
    # The document count is the period's, not the archive's: eight documents were handed in,
    # six of them May's.
    assert rows["documentos_del_periodo"][1] == Decimal("6")


def test_a_period_whose_facts_do_not_balance_is_reported_not_hidden() -> None:
    unbalanced = _entry(
        PURCHASE_A,
        (_line(AccountRole.GASTO, LineSide.DEBE, "100.00", 0, "base"),),
    )
    report = project_period(
        period=PERIOD,
        client_rfc=CLIENT,
        entries=(unbalanced,),
        documents=_documents(),
        mapping=MAPPING,
    )

    codes = {finding.code for finding in report.findings}
    assert ExportFindingCode.UNBALANCED_ENTRY.value in codes
    assert ExportFindingCode.UNBALANCED_PERIOD.value in codes


def test_an_entry_without_an_archived_document_is_a_finding() -> None:
    report = _report()

    codes = {(finding.code, finding.subject) for finding in report.findings}  # type: ignore[attr-defined]
    assert (ExportFindingCode.ENTRY_WITHOUT_DOCUMENT.value, MISSING.value) not in codes
    orphan = _entry(MISSING, (), rule_id="4.12", state=PostingState.SKIPPED)
    orphan_report = project_period(
        period=PERIOD,
        client_rfc=CLIENT,
        entries=(orphan,),
        documents=_documents(),
        mapping=MAPPING,
    )
    assert ExportFindingCode.ENTRY_WITHOUT_DOCUMENT.value in {
        finding.code for finding in orphan_report.findings
    }


def test_an_empty_period_says_so_instead_of_looking_complete() -> None:
    report = project_period(
        period=PERIOD,
        client_rfc=CLIENT,
        entries=(),
        documents=(),
        mapping=MAPPING,
    )

    assert {finding.code for finding in report.findings} == {
        ExportFindingCode.NO_POSTED_FACTS.value
    }
    assert report.workbook.sheet("Auxiliar_Proveedores").rows == ()


def test_the_policy_sheet_names_the_decision_each_posting_was_booked_under() -> None:
    sheet = _report().workbook.sheet("Politicas_Aplicadas")  # type: ignore[attr-defined]

    assert {row.values[0] for row in sheet.rows} == {"2026.01"}
    assert "2" in {row.values[1] for row in sheet.rows}
    assert {row.values[2] for row in sheet.rows} == {
        "4.1",
        "4.3",
        "4.4",
        "4.12",
        "unresolved_roles",
    }
    assumptions = " ".join(str(row.values[5]) for row in sheet.rows)
    assert AccountingAssumption.ASSUMED_PUE.value in assumptions


def test_a_float_is_refused_where_a_cell_is_written() -> None:
    with pytest.raises(ValueError, match="float"):
        Row(values=(1.5,))  # type: ignore[arg-type]
