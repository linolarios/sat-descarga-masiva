"""Tier-2: the desktop demo's golden path, through production adapters only (§7 + §8).

The unit suite pins the provider's contract against doubles; this module crosses every seam the
demo actually crosses. One call to ``perform(PROCESS, RUN)`` reaches:

    the committed constancia -> PdfCsfParser -> OnboardContributorUseCase
    the committed package    -> SafeZipExtractor -> FilesystemExtractedXmlReader
                             -> SatcfdiFiscalParser -> SatcfdiSignatureVerifier
                             -> project_document -> documents/review_flags
    the demo chart           -> propose -> PostingEligibilityValidator -> journal_entries

and the counts below are §7's and §8's own counters, not this test's arithmetic. The run is
deterministic: the package is committed bytes, the chart is ``demo-1``, and nothing reads the
network — the verifier returns ABSENT for a synthetic sello *before* any SAT certificate lookup.

What the counts say, in the demo's own terms: one CFDI 4.0 becomes a document, one CFDI 3.3 is
quarantined (§11: an unsupported version is never a partial parse), and the one document that
projects is *proposed* rather than posted because the projection resolves no fiscal status —
§8/posting-eligibility-gate refuses `UNKNOWN` (`UNKNOWN_SOURCE_STATE`) instead of presuming a
VIGENTE document. A proposal with an entry is a posting; a refusal without one is not, which is
why ``postings`` is 1 and ``refused`` is 0.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from openpyxl import load_workbook  # type: ignore[import-untyped]

from fixtures.package_builder import build_package_bytes, package_members
from sat_descarga_masiva.application.ports.desktop_screens import (
    HistoryView,
    OperationStatus,
    Period,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.composition.seed_evidence import seed
from sat_descarga_masiva.contabilidad.journal import PostingState
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from support.installation import build_installation, seed_launch

PERIOD = Period(2026, 11)


def _provider(workdir: Path) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=workdir,
        data_root=build_installation(workdir.parent / "datos"),
        selected_client="AAA010101AAA",
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    return provider


def _settle(provider: DesktopScreenProvider, *, limit: float = 60.0) -> None:
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the demo operation never finished")
        time.sleep(0.01)


def test_the_demo_process_screen_runs_and_reports_the_golden_counts(tmp_path: Path) -> None:
    provider = _provider(tmp_path / "work")

    view = provider.query(ScreenName.PROCESS)
    assert view.available is True

    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    assert started.accepted is True
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.operation == "process"
    assert report.status == "completed"
    assert report.failed_stage is None
    assert report.documents == 1

    counts = {stage.stage: dict(stage.counts) for stage in report.stages}
    # Since M4/M5 the run also produces the period's two reports, and they are stages like any
    # other: the screen reads their counters from the run it persisted.
    # No `onboarding` stage: Process only reads the profile `[C]` created.
    assert list(counts) == ["fiscal", "accounting", "export", "diot"]
    # The run read evidence the download had already retained, so it ingested no package.
    assert counts["fiscal"]["parsed"] == 1
    assert counts["fiscal"] == {
        "parsed": 1,
        "quarantined": 1,
        "failed": 0,
        "conflicted": 0,
        "out_of_period": 0,
        "undated": 0,
    }
    assert counts["accounting"] == {
        "posted": 0,
        "proposed": 1,
        "skipped": 0,
        "refused": 0,
        "postings": 1,
    }
    assert counts["export"] == {"sheets": 9, "rows": 13, "findings": 1, "files": 1}
    # §9's gate: the demo's constancia establishes no DIOT obligation, so the draft is built and
    # refused — no file — and the report says so.
    assert counts["diot"] == {"rows": 0, "refusals": 1, "findings": 2, "files": 0}
    # "no file" is not one answer: the stage's own message names which one it was (§9).
    messages = {stage.stage: stage.message for stage in report.stages}
    assert messages["diot"] in {"not_obligated", "obligation_undetermined"}
    assert messages["export"] is None


def test_the_demo_reports_the_workbook_it_wrote(tmp_path: Path) -> None:
    """The output names are the run's own facts, read from the directory it wrote into."""
    provider = _provider(tmp_path / "work")
    provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.outputs == ("AAA010101AAA_202611.xlsx",)
    assert (tmp_path / "datos" / "output" / report.outputs[0]).is_file()


def test_the_run_left_the_documents_the_extraction_derived(tmp_path: Path) -> None:
    """Read back through the stores' own readers: one document row, one proposed posting."""
    provider = _provider(tmp_path / "work")
    provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    _settle(provider)

    uuid = Uuid(demo_assets.PROJECTED_UUID)
    record = provider.documents.get(Rfc(demo_assets.DEMO_RFC), uuid)
    assert record is not None
    assert record.contributor_rfc == Rfc(demo_assets.DEMO_RFC)
    assert record.source_hash  # the extracted artifact's hash, never a re-parse

    entries = provider.journal.for_source(Rfc(demo_assets.DEMO_RFC), uuid)
    assert len(entries) == 1
    assert entries[0].posting_state is PostingState.PROPOSED
    assert entries[0].mapping_version == "demo-1"


# --- a partial run: two documents parsed, one refused ------------------------------


#: The two documents November can date, and the one the fiscal stage refuses (§11: 3.3).
FIRST = "9F3C2C4E-1B7A-4E4F-9A11-0A1B2C3D4E5F"
SECOND = "8E2B1B3D-0A69-4D3E-8911-9F0A1B2C3D4E"
#: The name the extractor gives the refused member: a package names an artifact after its TFD
#: UUID, so the fiscal stage's note and the file on disk carry the same identifier.
REFUSED = Path(package_members(("cfdi_ingreso_3_3.xml",))[0].name).stem


def _seed(root: Path, tmp_path: Path, fixture: str, *, fecha: str, uuid: str | None) -> None:
    """Store and extract one member as its own package — the layout a download leaves (§6)."""
    name = fixture if uuid is None else uuid[:8]
    package = tmp_path / f"evidencia-{name}.zip"
    package.write_bytes(build_package_bytes((fixture,), fecha=fecha, uuid=uuid))
    assert seed(root, demo_assets.DEMO_RFC, package, period="2026-11") >= 1


def _table_values(root: Path, sql: str) -> set[str]:
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        return {row[0] for row in conn.execute(sql)}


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


def test_a_package_with_one_refused_document_completes_and_reports_the_refusal(
    tmp_path: Path,
) -> None:
    """§7's rule for a *partial* batch: `FAILED` means nothing parsed, and here two did.

    The month holds two CFDI 4.0 the fiscal stage parses and one CFDI 3.3 it refuses (§11: an
    unsupported version is never a partial parse, so it is quarantined rather than projected).
    The run completes, the two valid documents reach the ledger and the workbook, and the refused
    one reaches neither — it stays in the archive, named by the fiscal stage's own note, with no
    document row and no review fact (today's honest behaviour; see
    ``test_p4_undated_document.py`` for why a persisted flag would need a subject kind this
    application does not have).

    History reports the completed run and its parsed-document count. The *quarantine* count is
    not a History field: it lives in the run's persisted stage report, which is what the panel
    reads for counts — asserted here from the run row's own fiscal report.

    The DIOT is checked at its only input, the ledger: the demo constancia establishes no DIOT
    obligation, so the stage drafts, refuses the file and reports ``not_obligated`` — the refused
    document is excluded because no entry and no document row exist for it, not because the
    obligation hid it (``test_p4_undated_document.py`` drives the obligated case).
    """
    root = build_installation(tmp_path / "datos", demo_assets.DEMO_RFC, evidence=False)
    _seed(root, tmp_path, "cfdi_tfd_4_0.xml", fecha="2026-11-05T10:00:00", uuid=FIRST)
    _seed(root, tmp_path, "cfdi_tfd_4_0.xml", fecha="2026-11-06T10:00:00", uuid=SECOND)
    _seed(root, tmp_path, "cfdi_ingreso_3_3.xml", fecha="2026-11-07T10:00:00", uuid=None)

    provider = build_screen_provider(
        workdir=tmp_path / "work" / "source", data_root=root, selected_client="AAA010101AAA"
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    try:
        started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
        assert started.accepted is True
        _settle(provider)

        report = provider.progress.report
        assert report is not None
        assert report.status == "completed", "two documents parsed: this is not a failed run"
        assert report.failed_stage is None
        assert report.documents == 2

        counts = {stage.stage: dict(stage.counts) for stage in report.stages}
        assert counts["fiscal"] == {
            "parsed": 2,
            "quarantined": 1,
            "failed": 0,
            "conflicted": 0,
            "out_of_period": 0,
            "undated": 0,
        }
        assert {"accounting", "export", "diot"}.issubset(counts), "the run went all the way"

        # The two valid documents are real facts: a projection row and a keyed entry each.
        for uuid in (FIRST, SECOND):
            record = provider.documents.get(Rfc(demo_assets.DEMO_RFC), Uuid(uuid))
            assert record is not None, uuid
            assert provider.journal.for_source(Rfc(demo_assets.DEMO_RFC), Uuid(uuid))
        assert _table_values(root, "SELECT uuid FROM documents") == {FIRST, SECOND}
        assert _table_values(root, "SELECT source_uuid FROM journal_entries") == {FIRST, SECOND}

        # The refused one is retained as evidence, named by the note, and nothing else.
        extracted = root / demo_assets.DEMO_RFC / "source" / "extracted"
        assert sorted(extracted.rglob(f"{REFUSED}.xml")), "the refused artifact was dropped"
        fiscal_note = next(stage.message for stage in report.stages if stage.stage == "fiscal")
        assert REFUSED in (fiscal_note or ""), "the note says which artifact it was"
        assert "3.3" in (fiscal_note or ""), "and why it was refused"
        assert not any(
            REFUSED in subject
            for subject in _table_values(root, "SELECT subject_id FROM review_flags")
        ), "a persisted review fact would need a subject kind this application does not have"

        # Excel: both valid documents are printed, the refused artifact is not.
        cells = _workbook_cells(root / "output" / f"{demo_assets.DEMO_RFC}_202611.xlsx")
        assert {FIRST, SECOND} <= cells
        assert not any(REFUSED in cell for cell in cells)

        # History: one completed run for the month, naming the taxpayer and its two documents.
        history = provider.query(ScreenName.HISTORY)
        assert isinstance(history, HistoryView)
        record = next(row for row in history.records if row.period == PERIOD)
        assert record.outcome is OperationStatus.COMPLETED
        assert record.detail is None, "no stage failed, so none is named"
        assert record.documents == 2
        assert record.client_rfc == demo_assets.DEMO_RFC
        # History lists what exists: the workbook this run wrote. §9's draft was refused for
        # lack of a stated obligation, and a refusal writes no file, so there is none to list.
        assert {export.kind for export in record.exports} == {"xlsx"}
        assert next(iter(record.exports)).generated_by_this_run is True
        assert counts["diot"]["files"] == 0
        diot_message = next(stage.message for stage in report.stages if stage.stage == "diot")
        assert diot_message in {"not_obligated", "obligation_undetermined"}
    finally:
        provider.close()
