"""Tier-2: accounting → Excel → DIOT over the committed chart (§11 M4/§9).

Production code only. The real `YamlMappingProvider` reads `tests/fixtures/mappings`; the real
`propose` selects §8's rows; the real `PostingEligibilityValidator` assigns the posting state;
the real in-memory stores are read back through `InMemoryLedgerQuery`; the real `openpyxl`
adapter writes the workbook and the real sink stores it; the real DIOT projection and gate
decide whether a `.txt` may exist.

The scenario is the one a milestone cannot fake: **two vendors and a credit note**. The credit
note is a received CFDI `E`, and §8a/egreso-cash-basis keeps it `PROPOSED` until a restitutive
evidence seam exists — so this tier proves the chain *and* the gate, and asserts that the draft
never prints a figure the ledger did not post.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook  # type: ignore[import-untyped]

from sat_descarga_masiva.application.use_cases.execute_accounting import ExecuteAccountingUseCase
from sat_descarga_masiva.application.use_cases.export_period import ExecuteExportUseCase
from sat_descarga_masiva.application.use_cases.generate_diot import GenerateDiotUseCase
from sat_descarga_masiva.contabilidad.journal import PostingState
from sat_descarga_masiva.contabilidad.rules.posting import SUPPORTED_RULES
from sat_descarga_masiva.contabilidad.validator import PostingEligibilityValidator
from sat_descarga_masiva.diot.obligation import DiotObligation
from sat_descarga_masiva.diot.profiles.diot_2025 import DIOT_2025
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocumentStatus
from sat_descarga_masiva.domain.model.metadata_snapshot import MetadataSnapshot
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.raw_cfd import (
    RawCfd,
    RawCfdiRelacionados,
    RawConcepto,
    RawImpuestos,
    RawTraslado,
)
from sat_descarga_masiva.domain.model.review import ReviewSubjectKind
from sat_descarga_masiva.domain.model.signature import SignatureOutcome, SignatureVerdict
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.export.projection import project_period
from sat_descarga_masiva.export.workbook import SHEETS
from sat_descarga_masiva.fiscal.projection import project_document
from sat_descarga_masiva.infrastructure.export.xlsx_workbook import OpenpyxlWorkbookWriter
from sat_descarga_masiva.infrastructure.mapping.yaml_mapping import YamlMappingProvider
from sat_descarga_masiva.infrastructure.output.filesystem_output import FilesystemOutputSink
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryDocumentRepository,
    InMemoryJournalEntryStore,
    InMemoryLedgerQuery,
    InMemoryMetadataSnapshotStore,
    InMemoryReviewFlagStore,
)

MAPPINGS = Path(__file__).parent.parent / "fixtures" / "mappings"
CLIENT = Rfc("AAA010101AAA")
VENDOR_B = Rfc("BBB010101BBB")
VENDOR_C = Rfc("CCC010101CCC")
GASTO = "84111506"
PERIOD = "2025-05"
SOURCE_HASH = "c" * 64
RECORDED_AT = datetime(2026, 2, 1, 9, 30, tzinfo=UTC)
VERIFIED = SignatureVerdict(SignatureOutcome.VALID, "the emisor sello and the TFD SelloSAT verify")

PURCHASE_B = Uuid("333E4567-E89B-12D3-A456-000000000011")
PURCHASE_B2 = Uuid("333E4567-E89B-12D3-A456-000000000014")
PURCHASE_C = Uuid("333E4567-E89B-12D3-A456-000000000012")
CREDIT_NOTE = Uuid("333E4567-E89B-12D3-A456-000000000013")


@dataclass(frozen=True)
class _Clock:
    moment: datetime

    def now(self) -> datetime:
        return self.moment


def _raw(
    uuid: Uuid,
    *,
    vendor: Rfc,
    tipo: str = "I",
    metodo_pago: str = "PUE",
    subtotal: str = "100.00",
    iva: str = "16.00",
    total: str = "116.00",
    relacionado: Uuid | None = None,
) -> RawCfd:
    """A coherent received comprobante as source facts (§6)."""
    relacion = (RawCfdiRelacionados("01", (relacionado.value,)),) if relacionado is not None else ()
    return RawCfd(
        tipo=tipo,
        version="4.0",
        moneda="MXN",
        tipo_cambio=None,
        emisor_rfc=vendor.value,
        receptor_rfc=CLIENT.value,
        conceptos=(RawConcepto(GASTO, "1", subtotal, subtotal, None),),
        impuestos=RawImpuestos(
            traslados=(RawTraslado("002", "Tasa", "0.16", iva, subtotal),),
            total_traslados=iva,
        ),
        total=total,
        subtotal=subtotal,
        uuid=uuid.value,
        fecha="2025-05-20T10:00:00",
        metodo_pago=metodo_pago,
        cfdi_relacionados=relacion,
    )


def _document(
    uuid: Uuid, vendor: Rfc, *, tipo: str = "I", fecha: str = "2025-05-20"
) -> DocumentRecord:
    """One projection row, dated by its own raw's header ``Fecha`` (§8a)."""
    return DocumentRecord(
        uuid=uuid,
        contributor_rfc=CLIENT,
        perspective=Perspective.RECIBIDO,
        tipo=tipo,
        version="4.0",
        moneda="MXN",
        emisor_rfc=vendor,
        receptor_rfc=CLIENT,
        source_hash=SOURCE_HASH,
        first_seen_at=RECORDED_AT,
        last_seen_at=RECORDED_AT,
        fecha=date.fromisoformat(fecha),
    )


@dataclass(frozen=True)
class _Chain:
    """One wired month: the ledger, both reports and the directory they write into."""

    entries: InMemoryJournalEntryStore
    documents: InMemoryDocumentRepository
    snapshots: InMemoryMetadataSnapshotStore
    flags: InMemoryReviewFlagStore
    ledger: InMemoryLedgerQuery


def _chain(raws: tuple[RawCfd, ...]) -> _Chain:
    """Run the production accounting stage over the raws and keep what it wrote."""
    provider = YamlMappingProvider(MAPPINGS)
    journal = InMemoryJournalEntryStore()
    documents = InMemoryDocumentRepository()
    snapshots = InMemoryMetadataSnapshotStore()
    flags = InMemoryReviewFlagStore()
    use_case = ExecuteAccountingUseCase(
        mapping=provider,
        validator=PostingEligibilityValidator(provider, supported_rules=SUPPORTED_RULES),
        store=journal,
        clock=_Clock(RECORDED_AT),
        snapshots=snapshots,
    )
    for raw in raws:
        uuid = Uuid(raw.uuid or "")
        snapshots.append(
            MetadataSnapshot(
                uuid=uuid,
                contributor_rfc=CLIENT,
                status=FiscalDocumentStatus.VIGENTE,
                retrieved_at=RECORDED_AT,
                source_hash=SOURCE_HASH,
            )
        )
        documents.save(
            _document(uuid, Rfc(raw.emisor_rfc), tipo=raw.tipo, fecha=(raw.fecha or "")[:10])
        )
        processed = project_document(
            raw,
            VERIFIED,
            source_hash=SOURCE_HASH,
            contributor_rfc=CLIENT,
            artifact_uuid=raw.uuid or "",
        )
        result = use_case.execute(processed, contributor_rfc=CLIENT)
        for flag in result.decision.review_flags:
            flags.open_flag(
                subject_kind=ReviewSubjectKind.DOCUMENT,
                subject_id=uuid.value,
                flag=flag,
                occurred_at=RECORDED_AT,
            )
    return _Chain(
        journal,
        documents,
        snapshots,
        flags,
        InMemoryLedgerQuery(journal, documents),
    )


def _month() -> _Chain:
    """Two vendors, one of them with two purchases, plus a credit note (§11 M4/§9)."""
    return _chain(
        (
            _raw(PURCHASE_B, vendor=VENDOR_B),
            _raw(
                PURCHASE_B2,
                vendor=VENDOR_B,
                subtotal="60.00",
                iva="9.60",
                total="69.60",
            ),
            _raw(
                PURCHASE_C,
                vendor=VENDOR_C,
                metodo_pago="PPD",
                subtotal="200.00",
                iva="32.00",
                total="232.00",
            ),
            _raw(
                CREDIT_NOTE,
                vendor=VENDOR_B,
                tipo="E",
                subtotal="50.00",
                iva="8.00",
                total="58.00",
                relacionado=PURCHASE_B,
            ),
        )
    )


def _export(chain: _Chain, tmp_path: Path) -> object:
    return ExecuteExportUseCase(
        ledger=chain.ledger,
        mapping=YamlMappingProvider(MAPPINGS),
        writer=OpenpyxlWorkbookWriter(),
        sink=FilesystemOutputSink(tmp_path),
        review=chain.flags,
    ).execute(client_rfc=CLIENT, period=PERIOD)


def test_the_accounting_stage_posted_both_vendors_and_refused_the_credit_note() -> None:
    chain = _month()
    states = {
        entry.source_uuid.value: entry.posting_state
        for entry in chain.ledger.entries_for(CLIENT, PERIOD)
    }

    assert states[PURCHASE_B.value] is PostingState.POSTED
    assert states[PURCHASE_C.value] is PostingState.POSTED
    # §8a/egreso-cash-basis refuses the note at *document* level here: the original cannot be
    # re-read (no document/XML seam in this harness), so nothing is keyed and nothing posts.
    assert CREDIT_NOTE.value not in states


def test_the_workbook_is_written_from_the_ledger_and_reads_back(tmp_path: Path) -> None:
    result = _export(_month(), tmp_path)

    assert result.written_as == "AAA010101AAA_202505.xlsx"
    book = load_workbook(tmp_path / result.written_as)
    assert book.sheetnames == list(SHEETS)

    vendors = {
        row[2].value
        for row in book["Auxiliar_Proveedores"].iter_rows(
            min_row=2, max_row=book["Auxiliar_Proveedores"].max_row
        )
    }
    assert {VENDOR_B.value, VENDOR_C.value} <= vendors
    accounts = {row[0].value for row in book["Resumen_IVA"].iter_rows(min_row=2)}
    assert "iva_acred_pagado" in accounts and "iva_acred_pendiente" in accounts


def test_the_credit_note_is_in_review_not_in_the_sub_ledgers(tmp_path: Path) -> None:
    report = _export(_month(), tmp_path).report
    review = report.workbook.sheet("Requiere_Revision")
    catalog = report.workbook.sheet("Catalogo_Sin_Asiento")
    proveedores = report.workbook.sheet("Auxiliar_Proveedores")

    # the note never became an accounting fact, so no vendor row carries it…
    assert {row.values[2] for row in proveedores.rows} == {VENDOR_B.value, VENDOR_C.value}
    assert all(row.values[5] is not None for row in proveedores.rows)
    # …and both places a human looks name it: the archive catalog and the review sheet.
    assert CREDIT_NOTE.value in {row.values[0] for row in catalog.rows}
    review_subjects = {row.values[0] for row in review.rows}
    assert CREDIT_NOTE.value in review_subjects
    reasons = " ".join(str(row.values[5]) for row in review.rows)
    assert "missing_source_field" in reasons


def test_the_draft_carries_one_row_per_vendor_from_the_posted_ledger(tmp_path: Path) -> None:
    chain = _month()
    result = GenerateDiotUseCase(
        ledger=chain.ledger,
        profile=DIOT_2025,
        sink=FilesystemOutputSink(tmp_path),
        obligation=lambda client_rfc: DiotObligation.OBLIGATED,
    ).execute(client_rfc=CLIENT, period=PERIOD)

    assert [row.vendor_rfc for row in result.projection.rows] == [
        VENDOR_B.value,
        VENDOR_C.value,
    ]
    # two purchases aggregated into one row: 100.00 + 60.00, IVA 16.00 + 9.60
    assert result.projection.rows[0].amount("tasa16_total") == 160
    assert result.projection.rows[0].amount("tasa16_acred_exclusiva") == Decimal("25.60")
    assert result.projection.rows[0].documents == 2
    assert result.projection.rows[1].amount("tasa16_acred_exclusiva") == 32
    # the refused credit note is not an accounting fact, so it is not a DIOT figure (§8)
    assert result.projection.rows[0].amount("tasa16_devoluciones") == 0


def test_an_unverified_layout_writes_no_file_through_the_same_chain(tmp_path: Path) -> None:
    """§9's gate: a layout that is not documented still produces no file, whatever the month."""
    chain = _month()
    result = GenerateDiotUseCase(
        ledger=chain.ledger,
        profile=replace(DIOT_2025, specification_verified=False),
        sink=FilesystemOutputSink(tmp_path),
        obligation=lambda client_rfc: DiotObligation.OBLIGATED,
    ).execute(client_rfc=CLIENT, period=PERIOD)

    assert result.emitted is False
    assert sorted(tmp_path.iterdir()) == []
    assert "diot_profile_unverified" in {finding.code for finding in result.refusals}


def test_the_production_profile_writes_two_rows_of_fifty_four_fields(tmp_path: Path) -> None:
    """The file path §9 needs, end to end, through the verified production profile."""
    chain = _month()
    result = GenerateDiotUseCase(
        ledger=chain.ledger,
        profile=DIOT_2025,
        sink=FilesystemOutputSink(tmp_path),
        obligation=lambda client_rfc: DiotObligation.OBLIGATED,
    ).execute(client_rfc=CLIENT, period=PERIOD)

    assert result.emitted is True
    assert result.written_as == "AAA010101AAA_DIOT_202505.txt"
    content = (tmp_path / result.written_as).read_bytes()

    # parsed independently of the serializer: bytes → text → lines → pipes
    assert not content.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in content
    assert content.endswith(b"\n")
    lines = content.decode("utf-8").splitlines()
    assert len(lines) == 2
    rows = [line.split("|") for line in lines]
    assert [len(row) for row in rows] == [54, 54]
    assert [line.count("|") for line in lines] == [53, 53]
    assert [row[2] for row in rows] == [VENDOR_B.value, VENDOR_C.value]
    assert [row[0] for row in rows] == ["04", "04"]
    assert [row[1] for row in rows] == ["85", "85"]
    assert [row[53] for row in rows] == ["01", "01"]
    assert rows[0][11] == "160"  # tasa16_total, aggregated over two purchases
    assert rows[0][21] == "26"  # tasa16_acred_exclusiva 25.60, rounded to whole pesos
    assert rows[1][21] == "32"


def test_the_same_month_serializes_to_the_same_file_twice(tmp_path: Path) -> None:
    chain = _month()
    use_case = lambda directory: GenerateDiotUseCase(  # noqa: E731 - one wiring, two runs
        ledger=chain.ledger,
        profile=DIOT_2025,
        sink=FilesystemOutputSink(directory),
        obligation=lambda client_rfc: DiotObligation.OBLIGATED,
    )

    first = use_case(tmp_path / "one").execute(client_rfc=CLIENT, period=PERIOD)
    second = use_case(tmp_path / "two").execute(client_rfc=CLIENT, period=PERIOD)

    assert (tmp_path / "one" / first.written_as).read_bytes() == (
        tmp_path / "two" / second.written_as
    ).read_bytes()


def test_the_projection_and_the_workbook_agree_on_the_iva_totals(tmp_path: Path) -> None:
    """§9's draft is a reconciliation artifact: its figures must equal the report's."""
    chain = _month()
    report = project_period(
        period=PERIOD,
        client_rfc=CLIENT,
        entries=chain.ledger.entries_for(CLIENT, PERIOD),
        documents=chain.ledger.documents_for(CLIENT),
        mapping=YamlMappingProvider(MAPPINGS).mapping_for(CLIENT),
    )
    summary = {row.values[0]: row.values[4] for row in report.workbook.sheet("Resumen_IVA").rows}
    draft = GenerateDiotUseCase(
        ledger=chain.ledger,
        profile=DIOT_2025,
        obligation=lambda client_rfc: DiotObligation.OBLIGATED,
    ).execute(client_rfc=CLIENT, period=PERIOD)
    draft_total = sum(
        (row.amount("tasa16_acred_exclusiva") for row in draft.projection.rows), start=0
    )

    assert draft_total == (summary["iva_acred_pagado"] + summary["iva_acred_pendiente"])
