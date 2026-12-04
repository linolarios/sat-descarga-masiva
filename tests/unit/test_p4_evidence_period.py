"""§7/§8a: the fiscal stage processes the *requested month*, never whatever is on disk.

A run names one accounting period (``YYYY-MM``). Before this, the period was validated
metadata and selected nothing, so a ``[P]`` on November booked every extracted CFDI the
folder held — December's invoices included — into November's ledger and November's workbook.
That is not a display problem: the ledger is what the DIOT and the Excel report read.

What this module pins:

- **The fiscal date decides, not the folder.** ``source/extracted/<tipo>/`` classifies a
  document by *type* (ingreso/egreso/…), never by month, so a folder name can never be used
  as evidence of a period. The month comes from the CFDI header ``Fecha`` — the same calendar
  date §8a/fiscal-document-fecha dates a journal entry by, which is also why a REP's
  ``FechaPago`` does not move it (rule 4.5).
- **Nothing outside the month reaches fiscal parsing or the ledger.** The check runs on the
  bytes before the parser is called, so an out-of-period document is not parsed, not
  verified, not projected, not persisted and never handed to accounting.
- **An undatable document is not hidden.** A CFDI whose ``Fecha`` cannot be read is a review
  case downstream (§8/posting-eligibility-gate), so it is processed and counted ``undated``
  rather than dropped by a filter that would otherwise erase it.
- **An empty month is an explicit answer.** When every artifact belongs elsewhere the stage
  says so in its own message and reports ``parsed=0``, which §7 turns into a failed run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from sat_descarga_masiva.application.use_cases.process_documents import (
    ProcessDocumentsUseCase,
)
from sat_descarga_masiva.domain.errors import XmlParseError
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.fiscal_document import (
    FiscalDocument,
    Impuestos,
    ParseOutcome,
)
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.pipeline_run import StageReport
from sat_descarga_masiva.domain.model.raw_cfd import RawCfd, RawImpuestos
from sat_descarga_masiva.domain.model.review import (
    ReviewFlagRecord,
    ReviewFlags,
    ReviewSubjectKind,
)
from sat_descarga_masiva.domain.model.signature import SignatureOutcome, SignatureVerdict
from sat_descarga_masiva.domain.model.source import ExtractedXml, sha256_hex
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.fiscal.projection import ProcessedDocument

RFC = Rfc("AAA010101AAA")
ISSUER = Rfc("BBB010101BBB")
NOVEMBER = "2026-11"
DECEMBER = "2026-12"

UUID_NOV = "123E4567-E89B-12D3-A456-426614174000"
UUID_DEC = "4E80345D-917F-40BB-A98F-4A73939353C5"
UUID_UNDATED = "5E80345D-917F-40BB-A98F-4A73939353C5"

NOV_XML = b"<cfdi:Comprobante TipoDeComprobante='I' Fecha='2026-11-05T10:00:00'/>"
DEC_XML = b"<cfdi:Comprobante TipoDeComprobante='I' Fecha='2026-12-01T09:00:00'/>"
UNDATED_XML = b"<cfdi:Comprobante TipoDeComprobante='I'/>"
HASH = sha256_hex(NOV_XML)
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _artifact(uuid: str, data: bytes, *, tipo: str = "ingreso") -> ExtractedXml:
    return ExtractedXml(uuid=uuid, tipo=tipo, sha256=sha256_hex(data))


def _raw(uuid: str | None = None) -> RawCfd:
    """A parsed-but-empty CFDI: this module is about *when* the parser is called."""
    return RawCfd(
        uuid=uuid,
        version="4.0",
        tipo="I",
        emisor_rfc=ISSUER.value,
        receptor_rfc=RFC.value,
        moneda="MXN",
        tipo_cambio=None,
        subtotal=None,
        descuento=None,
        total=None,
        fecha=None,
        forma_pago=None,
        metodo_pago=None,
        regimen_fiscal_receptor=None,
        conceptos=(),
        impuestos=RawImpuestos(traslados=(), retenciones=()),
        pagos=(),
        cfdi_relacionados=(),
    )


def _projected(uuid: str) -> ProcessedDocument:
    return ProcessedDocument(
        outcome=ParseOutcome.PARSED,
        document=FiscalDocument(
            tipo="I",
            version="4.0",
            moneda="MXN",
            tipo_cambio=None,
            emisor_rfc=ISSUER,
            receptor_rfc=RFC,
            conceptos=(),
            impuestos=Impuestos(),
            total=None,
            source_hash=HASH,
            source_uuid=Uuid(uuid),
            review_flags=ReviewFlags(),
        ),
        perspective=Perspective.RECIBIDO,
    )


class _Reader:
    """Hands back the artifact's bytes; a missing entry is a caller bug, not a case."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self._files = files

    def read(self, artifact: ExtractedXml) -> bytes:
        return self._files[artifact.uuid]


class _Months:
    """A recorded fiscal-month reader: the contract the stage depends on."""

    def __init__(self, months: dict[bytes, str | None], log: list[str]) -> None:
        self._months = months
        self._log = log
        self.calls: list[bytes] = []

    def fiscal_month(self, data: bytes) -> str | None:
        self.calls.append(data)
        self._log.append("date")
        return self._months.get(data)


class _Parser:
    def __init__(self, log: list[str], faults: dict[str, Exception] | None = None) -> None:
        self._log = log
        self._faults = faults or {}
        self.calls: list[bytes] = []

    def parse(self, data: bytes, source_hash: str) -> RawCfd:
        self.calls.append(data)
        self._log.append("parse")
        fault = self._faults.get("next")
        if fault is not None:
            raise fault
        return _raw()


class _Verifier:
    def verify(self, data: bytes) -> SignatureVerdict:
        return SignatureVerdict(outcome=SignatureOutcome.VALID)


class _Projector:
    def __init__(self, log: list[str]) -> None:
        self._log = log
        self.calls: list[bytes] = []

    def __call__(
        self,
        raw: RawCfd,
        verdict: SignatureVerdict,
        *,
        source_hash: str,
        contributor_rfc: Rfc,
        artifact_uuid: str,
    ) -> ProcessedDocument:
        self._log.append("project")
        self.calls.append(b"")
        return _projected(artifact_uuid.upper())


class _Documents:
    def __init__(self) -> None:
        self.saved: list[DocumentRecord] = []

    def save(self, record: DocumentRecord) -> None:
        self.saved.append(record)

    def get(self, contributor_rfc: Rfc, uuid: Uuid) -> DocumentRecord | None:
        return None

    def by_client(self, contributor_rfc: Rfc) -> tuple[DocumentRecord, ...]:
        return ()


class _Flags:
    def open_flags(self, kind: ReviewSubjectKind, subject_id: str) -> tuple[ReviewFlagRecord, ...]:
        return ()

    def open_flag(self, **kwargs: object) -> None:
        return None


@contextmanager
def _transaction() -> Iterator[None]:
    yield


class _UnitOfWork:
    def transaction(self) -> Iterator[None]:
        return _transaction()


class _Clock:
    def now(self) -> datetime:
        return T0


@dataclass
class Harness:
    use_case: ProcessDocumentsUseCase
    log: list[str]
    months: _Months
    parser: _Parser
    projector: _Projector
    documents: _Documents
    collected: list[ProcessedDocument] = field(default_factory=list)


def _harness(
    *,
    files: dict[str, bytes],
    months: dict[bytes, str | None] | None = None,
    parse_faults: dict[str, Exception] | None = None,
) -> Harness:
    log: list[str] = []
    dates = _Months(months if months is not None else {}, log)
    parser = _Parser(log, parse_faults)
    projector = _Projector(log)
    documents = _Documents()
    use_case = ProcessDocumentsUseCase(
        reader=_Reader(files),  # type: ignore[arg-type]
        parser=parser,  # type: ignore[arg-type]
        verifier=_Verifier(),  # type: ignore[arg-type]
        projector=projector,  # type: ignore[arg-type]
        documents=documents,  # type: ignore[arg-type]
        flags=_Flags(),  # type: ignore[arg-type]
        transactions=_UnitOfWork(),  # type: ignore[arg-type]
        clock=_Clock(),  # type: ignore[arg-type]
        months=dates,
    )
    return Harness(
        use_case=use_case,
        log=log,
        months=dates,
        parser=parser,
        projector=projector,
        documents=documents,
    )


def _process(
    harness: Harness,
    artifacts: tuple[ExtractedXml, ...],
    *,
    period: str | None = NOVEMBER,
) -> StageReport:
    collected: list[ProcessedDocument] = []
    report = harness.use_case.process(
        artifacts,
        contributor_rfc=RFC,
        run_id="process-AAA010101AAA-2026-11",
        period=period,
        on_projected=collected.append,
    )
    harness.collected = collected
    return report


# --- the date is read before anything fiscal touches the document -----------


def test_the_fiscal_month_is_read_before_the_parser_is_called() -> None:
    """The filter is a boundary, not a cleanup: the order is the guarantee."""
    harness = _harness(
        files={UUID_NOV: NOV_XML, UUID_DEC: DEC_XML},
        months={NOV_XML: NOVEMBER, DEC_XML: DECEMBER},
    )
    _process(harness, (_artifact(UUID_NOV, NOV_XML), _artifact(UUID_DEC, DEC_XML)))

    assert harness.log == ["date", "parse", "project", "date"]
    assert harness.months.calls == [NOV_XML, DEC_XML]


def test_a_document_outside_the_period_never_reaches_the_fiscal_parser() -> None:
    harness = _harness(
        files={UUID_NOV: NOV_XML, UUID_DEC: DEC_XML},
        months={NOV_XML: NOVEMBER, DEC_XML: DECEMBER},
    )
    report = _process(harness, (_artifact(UUID_NOV, NOV_XML), _artifact(UUID_DEC, DEC_XML)))

    assert list(harness.parser.calls) == [NOV_XML]
    assert dict(report.counts)["parsed"] == 1
    assert dict(report.counts)["out_of_period"] == 1


def test_an_out_of_period_document_is_never_persisted_or_handed_to_accounting() -> None:
    harness = _harness(
        files={UUID_NOV: NOV_XML, UUID_DEC: DEC_XML},
        months={NOV_XML: NOVEMBER, DEC_XML: DECEMBER},
    )
    _process(harness, (_artifact(UUID_NOV, NOV_XML), _artifact(UUID_DEC, DEC_XML)))

    assert [record.uuid.value for record in harness.documents.saved] == [UUID_NOV]
    assert len(harness.collected) == 1
    assert harness.collected[0].document is not None
    assert harness.collected[0].document.source_uuid == Uuid(UUID_NOV)


def test_the_folder_a_document_sits_in_does_not_decide_its_period() -> None:
    """``source/extracted/<tipo>`` is a classification, never a month."""
    december_in_the_ingreso_folder = _artifact(UUID_DEC, DEC_XML, tipo="ingreso")
    harness = _harness(files={UUID_DEC: DEC_XML}, months={DEC_XML: DECEMBER})
    report = _process(harness, (december_in_the_ingreso_folder,))

    assert harness.projector.calls == []
    assert dict(report.counts)["parsed"] == 0
    assert dict(report.counts)["out_of_period"] == 1


# --- an undatable document is a review case, not a silent deletion ----------


def test_a_document_without_a_readable_fecha_is_processed_and_counted() -> None:
    harness = _harness(files={UUID_UNDATED: UNDATED_XML}, months={UNDATED_XML: None})
    report = _process(harness, (_artifact(UUID_UNDATED, UNDATED_XML),))

    assert dict(report.counts)["parsed"] == 1
    assert dict(report.counts)["undated"] == 1
    assert dict(report.counts)["out_of_period"] == 0


# --- the two edges: no filter, and nothing in the month --------------------


def test_without_a_period_nothing_is_filtered() -> None:
    """A caller that names no period keeps the behaviour it had (the CLI's own set)."""
    harness = _harness(
        files={UUID_NOV: NOV_XML, UUID_DEC: DEC_XML},
        months={NOV_XML: NOVEMBER, DEC_XML: DECEMBER},
    )
    report = _process(
        harness, (_artifact(UUID_NOV, NOV_XML), _artifact(UUID_DEC, DEC_XML)), period=None
    )

    assert dict(report.counts)["parsed"] == 2
    assert dict(report.counts)["out_of_period"] == 0
    assert harness.months.calls == [], "no period means no date read at all"


def test_a_month_with_no_evidence_says_so_instead_of_processing_everything() -> None:
    harness = _harness(
        files={UUID_NOV: NOV_XML, UUID_DEC: DEC_XML},
        months={NOV_XML: NOVEMBER, DEC_XML: DECEMBER},
    )
    report = _process(
        harness, (_artifact(UUID_NOV, NOV_XML), _artifact(UUID_DEC, DEC_XML)), period="2027-01"
    )

    counts = dict(report.counts)
    assert counts["parsed"] == 0
    assert counts["out_of_period"] == 2
    assert report.message is not None
    assert "2027-01" in report.message
    assert harness.parser.calls == []
    assert harness.documents.saved == []


def test_the_report_keeps_the_counts_it_already_had() -> None:
    """Adding a counter must not rename or drop the ones the screen already prints."""
    harness = _harness(
        files={UUID_NOV: NOV_XML},
        months={NOV_XML: NOVEMBER},
        parse_faults={"next": XmlParseError("not a CFDI")},
    )
    report = _process(harness, (_artifact(UUID_NOV, NOV_XML),))

    assert set(dict(report.counts)) == {
        "parsed",
        "quarantined",
        "failed",
        "conflicted",
        "out_of_period",
        "undated",
    }
    assert dict(report.counts)["failed"] == 1


@pytest.mark.parametrize(("period", "expected"), [(NOVEMBER, UUID_NOV), (DECEMBER, UUID_DEC)])
def test_each_month_sees_only_its_own_documents(period: str, expected: str) -> None:
    """The two-run shape of the defect: one folder, two different months."""
    harness = _harness(
        files={UUID_NOV: NOV_XML, UUID_DEC: DEC_XML},
        months={NOV_XML: NOVEMBER, DEC_XML: DECEMBER},
    )
    report = _process(
        harness, (_artifact(UUID_NOV, NOV_XML), _artifact(UUID_DEC, DEC_XML)), period=period
    )

    assert dict(report.counts)["parsed"] == 1
    assert [record.uuid.value for record in harness.documents.saved] == [expected]
