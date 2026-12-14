"""Acceptance: a CFDI whose date cannot be read never becomes a posting (§8a, §7, §8).

The question this answers is narrow and load-bearing: the period filter *keeps* a document it
cannot date (``undated``), so what stops it from reaching the ledger? Two independent things,
and this module pins both on the real adapters:

- the parser refuses a CFDI whose header ``Fecha`` is missing or unparsable, so such a document
  is counted ``failed`` by the fiscal stage and never becomes a projection at all. §7 requires
  exactly that shape: one malformed document is counted and the batch continues — it must not
  abort the run (the adapter translates satcfdi's ``KeyError``/``ValueError`` into
  ``XmlParseError`` for this reason);
- and even a document the parser *does* accept with ``fecha=None`` (a different parser, or a
  future one) cannot post: §8a/fiscal-document-fecha's date is part of the entry key, so the
  accounting layer refuses it with ``entry is None`` and a ``MISSING_SOURCE_FIELD`` flag
  (``tests/unit/test_m3_accounting_use_case.py::test_a11_…``). ``POSTED`` cannot even be
  constructed without an entry, so there is no route around it.
"""

from __future__ import annotations

import json
import sqlite3
import time
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook  # type: ignore[import-untyped]

from fixtures.package_builder import build_package_bytes
from sat_descarga_masiva.application.ports.desktop_screens import (
    Period,
    ProcessView,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.application.use_cases.export_period import ExecuteExportUseCase
from sat_descarga_masiva.application.use_cases.generate_diot import GenerateDiotUseCase
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.composition.seed_evidence import seed
from sat_descarga_masiva.diot.obligation import DiotObligation
from sat_descarga_masiva.diot.profiles.diot_2025 import DIOT_2025
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.export.workbook import SHEETS
from sat_descarga_masiva.infrastructure.client_layout import client_paths
from sat_descarga_masiva.infrastructure.export.xlsx_workbook import OpenpyxlWorkbookWriter
from sat_descarga_masiva.infrastructure.mapping.yaml_mapping import YamlMappingProvider
from sat_descarga_masiva.infrastructure.output.filesystem_output import FilesystemOutputSink
from sat_descarga_masiva.infrastructure.persistence.sqlite import SqliteLedgerQuery, open_database
from support.installation import build_installation, seed_launch

RFC = "AAA010101AAA"
NOVEMBER = Period(2026, 11)
#: The document the month can date, and the one it cannot.
DATED = "123E4567-E89B-12D3-A456-426614174000"
UNDATABLE = "4E80345D-917F-40BB-A98F-4A73939353C5"


def _seed(root: Path, *, uuid: str, fecha: str, period: str = "2026-11") -> None:
    package = root.parent / f"evidencia-{uuid[:8]}.zip"
    package.write_bytes(build_package_bytes(("cfdi_tfd_4_0.xml",), fecha=fecha, uuid=uuid))
    assert seed(root, RFC, package, period=period) >= 1


def _provider(tmp_path: Path, root: Path) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        settings_path=tmp_path / "instalacion" / "configuracion.conf",
        data_root=root,
        selected_client=RFC,
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    return provider


def _run(provider: DesktopScreenProvider, *, period: Period = NOVEMBER) -> None:
    view = provider.query(ScreenName.PROCESS)
    assert isinstance(view, ProcessView)
    assert view.available is True, view.detail
    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=period)
    assert started.accepted is True
    deadline = time.monotonic() + 60.0
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:  # pragma: no cover - a hang, not a failure
            raise AssertionError("the run never finished")
        time.sleep(0.01)


def _journal_source_uuids(root: Path) -> set[str]:
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        return {row[0] for row in conn.execute("SELECT source_uuid FROM journal_entries")}


def _document_uuids(root: Path) -> set[str]:
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        return {row[0] for row in conn.execute("SELECT uuid FROM documents")}


def test_an_undatable_cfdi_is_counted_failed_and_never_posted(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    _seed(root, uuid=DATED, fecha="2026-11-05T10:00:00")
    _seed(root, uuid=UNDATABLE, fecha="2026-13-45T99:99:99")  # a date no calendar has

    provider = _provider(tmp_path, root)
    try:
        _run(provider)

        report = provider.progress.report
        assert report is not None
        fiscal = next(stage for stage in report.stages if stage.stage == "fiscal")
        counts = dict(fiscal.counts)
        assert counts["parsed"] == 1, "the dated document became a projection"
        assert counts["failed"] == 1, "the undatable one is a counted document fault"
        assert counts["out_of_period"] == 0
        assert "not readable" in (fiscal.message or ""), "the reason travels with the count"

        # §7: one malformed document does not abort the run — the month is still reported.
        assert report.status == "completed"
        assert report.documents == 1

        # And it is nowhere near the ledger.
        assert _journal_source_uuids(root) == {DATED}
        assert _document_uuids(root) == {DATED}, "no projection row, so nothing to account"
        # Process only reads the profile (onboarding belongs to `[C]`), so no stage names it.
        assert report.stages and [stage.stage for stage in report.stages] == [
            "fiscal",
            "accounting",
            "export",
            "diot",
        ]
        accounting = next(stage for stage in report.stages if stage.stage == "accounting")
        counts = dict(accounting.counts)
        # One keyed entry and nothing else: ``posted`` may be 0 because the fixture's sello does
        # not verify (a review flag keeps it PROPOSED), and that distinction is §8's business —
        # what matters here is that only the dated document produced an entry at all.
        assert counts["postings"] == 1
        assert counts["refused"] == 0
    finally:
        provider.close()


# --- available for review, absent from every report --------------------------------


def _review_flag_subjects(root: Path) -> set[str]:
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        return {row[0] for row in conn.execute("SELECT subject_id FROM review_flags")}


def _extracted_artifacts(root: Path, uuid: str) -> list[Path]:
    """Every extracted file the archive holds for ``uuid`` — the evidence, as a person sees it."""
    extracted = client_paths(root, RFC).source / "extracted"
    return sorted(extracted.rglob(f"{uuid}.xml")) if extracted.is_dir() else []


def _workbook_cells(path: Path) -> set[str]:
    """Every non-empty cell of every sheet, as text: what the report *prints*, nothing else."""
    book = load_workbook(path)
    try:
        return {
            str(cell.value)
            for sheet in book.worksheets
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        }
    finally:
        book.close()


def _sheet_cells(path: Path, name: str) -> set[str]:
    """Every non-empty cell of one sheet — the rows a reader of that sheet would see."""
    book = load_workbook(path)
    try:
        return {
            str(cell.value)
            for row in book[name].iter_rows()
            for cell in row
            if cell.value is not None
        }
    finally:
        book.close()


def _reconciliation_value(path: Path, key: str) -> object:
    book = load_workbook(path)
    try:
        for row in book["Reconciliacion"].iter_rows(min_row=2):
            if row[0].value == key:
                return row[1].value
        raise AssertionError(f"{key} is not on Reconciliacion")
    finally:
        book.close()


def _document_dates(root: Path) -> dict[str, str | None]:
    """Each archived document's recorded ``fecha`` — the column the report scopes a period by."""
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        return {row[0]: row[1] for row in conn.execute("SELECT uuid, fecha FROM documents")}


def test_an_undated_cfdi_stays_available_for_review_and_reaches_no_report(tmp_path: Path) -> None:
    """The requirement, stated as the three things a person can check (§8a, §11 M4, §9).

    * **Available for review.** An undatable CFDI is *evidence*, so the run must not swallow it:
      its bytes stay in the archive under ``source/extracted/<tipo>/<uuid>.xml`` and the fiscal
      stage's own message names that artifact and the reason (§7: the count travels with a
      note, never a bare number).

    * **…and nothing more, today.** This is today's honest behaviour, asserted so that a future
      change is a conscious one: there is no ``documents`` row, no ``review_flags`` row and no
      journal fact for it. A persisted review fact would need a subject this application does
      not have — `ReviewSubjectKind` is ``DOCUMENT`` (keyed on a TFD UUID) or ``JOURNAL_ENTRY``
      (keyed on a fingerprint), and an artifact whose date cannot be read yields neither. If
      per-artifact flagging is ever added, this test fails on purpose.

    * **Excluded from the period's reports.** The dated document is in the workbook the run
      wrote, and the undated one is in no sheet — of *any* period's workbook, nor in a DIOT
      draft built from the same ledger. Both reports are produced by the real use cases over
      the run's own SQLite ledger, so the exclusion is the projection's, not this test's.

    The DIOT half is checked where §9 actually reads: the ledger. Its draft is POSTED-only, and
    this fixture's sello does not verify (so the dated document is PROPOSED and no row is
    expected for *any* vendor) — what proves the undated document cannot be declared is that it
    holds no entry and no document row for the draft to find.
    """
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    _seed(root, uuid=DATED, fecha="2026-11-05T10:00:00")
    _seed(root, uuid=UNDATABLE, fecha="2026-13-45T99:99:99")

    provider = _provider(tmp_path, root)
    try:
        _run(provider)
    finally:
        provider.close()

    # 1. The evidence is retained, and the stage message names it and its reason.
    assert _extracted_artifacts(root, UNDATABLE), "the artifact was dropped instead of kept"
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        row = conn.execute(
            "SELECT per_stage_json FROM pipeline_runs WHERE run_id = ?",
            ("process-AAA010101AAA-2026-11",),
        ).fetchone()
    assert row is not None
    fiscal_note = next(stage for stage in json.loads(row[0]) if stage["stage"] == "fiscal")
    assert UNDATABLE in (fiscal_note["message"] or ""), "the note points at the artifact"
    assert "not readable" in (fiscal_note["message"] or "")

    # 2. Today's honest absence: no projection, no review fact, no accounting fact.
    assert UNDATABLE not in _document_uuids(root)
    assert UNDATABLE not in _journal_source_uuids(root)
    assert UNDATABLE not in _review_flag_subjects(root), (
        "a persisted review fact for an undatable artifact would need a subject kind this "
        "application does not have: see ReviewSubjectKind"
    )
    assert DATED in _document_uuids(root), "the dated document is the control"

    # 3a. The workbook the run itself wrote for November names the dated document and not it.
    november = _workbook_cells(root / "output" / f"{RFC}_202611.xlsx")
    assert any(DATED in cell for cell in november), "the control document is in the report"
    assert not any(UNDATABLE in cell for cell in november)

    # 3b. No *other* period's workbook can name it either: the same real use case, over the
    #     same ledger, for the neighbouring month.
    connection = open_database(root / "sat-descarga.sqlite3")
    try:
        ledger = SqliteLedgerQuery(connection)
        elsewhere = tmp_path / "otros"
        december = ExecuteExportUseCase(
            ledger=ledger,
            mapping=YamlMappingProvider(root / "mappings"),
            writer=OpenpyxlWorkbookWriter(),
            sink=FilesystemOutputSink(elsewhere),
        ).execute(client_rfc=Rfc(RFC), period="2026-12")
        assert december.written_as == f"{RFC}_202612.xlsx"
        december_cells = _workbook_cells(elsewhere / f"{RFC}_202612.xlsx")
        assert not any(UNDATABLE in cell for cell in december_cells)
        # §11 M4's workbook is one client-period, so December lists December's documents only —
        # the November document is not December's business, in any sheet.
        assert not any(DATED in cell for cell in december_cells)

        # 3c. §9's only input is the ledger: no entry, no document row. An obligated client, so
        #     an empty draft is not the obligation's doing — there is nothing to declare.
        uuids = {document.uuid.value for document in ledger.documents_for(Rfc(RFC))}
        assert UNDATABLE not in uuids
        assert DATED in uuids
        diot = GenerateDiotUseCase(
            ledger=ledger,
            profile=DIOT_2025,
            obligation=lambda _client: DiotObligation.OBLIGATED,
        )
        for period in ("2026-11", "2026-12"):
            draft = diot.execute(client_rfc=Rfc(RFC), period=period)
            assert draft.obligation is DiotObligation.OBLIGATED
            assert not any(UNDATABLE in row.vendor_rfc for row in draft.projection.rows)
            assert draft.projection.rows == (), "no POSTED receipt exists, so no row is due"
    finally:
        connection.close()


# --- the workbook is a per-period deliverable --------------------------------------

DECEMBER = Period(2026, 12)
#: A document the December run can date, so both months have one of their own.
DEC = "7B1D6C2E-3F4A-4B5C-8D9E-0A1B2C3D4E5F"


def _period_label(period: Period) -> str:
    return f"{period.year:04d}-{period.month:02d}"


def test_each_periods_workbook_lists_only_its_own_period_documents(tmp_path: Path) -> None:
    """§11 M4's workbook is one client-period, so no sheet may print another month's document.

    Both months are run for real, so the archive holds a November document and a December one,
    each with its own journal entry. Each workbook is then rebuilt through the production use
    case over that archive — after both runs, which is the case a re-export meets. Without the
    period scope this test fails in *both* directions: November's workbook printed December's
    un-booked-in-November document in `Catalogo_Sin_Asiento`, and `Reconciliacion` counted the
    whole archive (2) instead of the month's 1.
    """
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    _seed(root, uuid=DATED, fecha="2026-11-05T10:00:00")
    _seed(root, uuid=UNDATABLE, fecha="2026-13-45T99:99:99")
    _seed(root, uuid=DEC, fecha="2026-12-04T09:00:00", period="2026-12")

    provider = _provider(tmp_path, root)
    try:
        _run(provider, period=NOVEMBER)
        _run(provider, period=DECEMBER)
    finally:
        provider.close()

    reports = tmp_path / "informes"
    connection = open_database(root / "sat-descarga.sqlite3")
    try:
        ledger = SqliteLedgerQuery(connection)
        written: dict[str, Path] = {}
        for period in (NOVEMBER, DECEMBER):
            name = _period_label(period)
            result = ExecuteExportUseCase(
                ledger=ledger,
                mapping=YamlMappingProvider(root / "mappings"),
                writer=OpenpyxlWorkbookWriter(),
                sink=FilesystemOutputSink(reports / name),
            ).execute(client_rfc=Rfc(RFC), period=name)
            assert result.written_as == f"{RFC}_{name.replace('-', '')}.xlsx"
            written[name] = reports / name / result.written_as
    finally:
        connection.close()

    assert set(written) == {"2026-11", "2026-12"}
    november = _workbook_cells(written["2026-11"])
    december = _workbook_cells(written["2026-12"])

    # Both directions: each workbook prints its own document and none of the other month's.
    assert any(DATED in cell for cell in november)
    assert any(DEC in cell for cell in december)
    assert not any(DEC in cell for cell in november), "December's document in November's workbook"
    assert not any(DATED in cell for cell in december), "November's document in December's"
    # The undatable artifact is a document row in neither month, so no sheet can name it.
    assert not any(UNDATABLE in cell for cell in november)
    assert not any(UNDATABLE in cell for cell in december)
    # The catalog is the *listing* that used to span the archive: it is now the period's.
    november_catalog = _sheet_cells(written["2026-11"], "Catalogo_Sin_Asiento")
    december_catalog = _sheet_cells(written["2026-12"], "Catalogo_Sin_Asiento")
    assert not any(DEC in cell for cell in november_catalog)
    assert not any(DATED in cell for cell in december_catalog)

    # The count is the month's, not the installation's: two documents are archived by now.
    assert _reconciliation_value(written["2026-11"], "documentos_del_periodo") == Decimal(1)
    assert _reconciliation_value(written["2026-12"], "documentos_del_periodo") == Decimal(1)
    assert len(_document_uuids(root)) == 2, "the archive really holds both months' documents"

    # The period comes from the column §8a/fiscal-document-fecha put there: each document's own
    # header date, recorded with its projection. The undated artifact has no row at all.
    assert _document_dates(root) == {DATED: "2026-11-05", DEC: "2026-12-04"}
    assert UNDATABLE not in _document_dates(root)

    # §11 M4's shape is untouched: still the nine sheets, in order.
    for path in written.values():
        book = load_workbook(path)
        try:
            assert book.sheetnames == list(SHEETS)
        finally:
            book.close()
