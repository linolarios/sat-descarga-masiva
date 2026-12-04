"""M7: what a launch keeps, read back by the next one — and what it refuses to claim.

Everything here goes through the desktop provider, because the decision under test is a
*composition* decision: given a database file, the screens' stores are the SQLite adapters
and a run outlives the window; given none, they are the per-process dicts the demo always
used. The assertions about what survives are made against the file itself, opened
independently, so "it survived" means "the row is on disk", not "the same object is still in
memory".

The second half is about honesty at the edges of that storage:

- run identity is one row per period (``process-YYYY-MM``), so a re-run *updates* the row
  rather than adding a second one — and no posting is booked twice;
- a report's file is deterministic per taxpayer and period, so a later attempt overwrites it.
  The record therefore tells "this run wrote it" apart from "the file is there", and a run
  that never reached the export stage claims nothing while the file stays listed.
"""

from __future__ import annotations

import io
import sqlite3
import threading
import time
import zipfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
    ExportRecord,
    HistoryView,
    OperationStatus,
    Period,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.demo_assets import DemoAssets
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_RFC,
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.pipeline_run import PipelineFlow, PipelineRun, StageReport
from sat_descarga_masiva.domain.model.results import Package
from sat_descarga_masiva.domain.model.source import sha256_hex
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid

PERIOD = Period(2026, 11)
#: §7's run identity: the taxpayer *and* the month, so two clients never share a row.
RUN_ID = f"process-{DEMO_RFC}-2026-11"
XLSX = f"{DEMO_RFC}_202611.xlsx"
DIOT = f"{DEMO_RFC}_DIOT_202611.txt"


def _paths(tmp_path: Path) -> tuple[Path, Path]:
    """The database and the report directory one launch would use, under ``tmp_path``."""
    root = tmp_path / "data"
    return root / "sat-descarga.sqlite3", root / "output"


def _provider(tmp_path: Path, **kwargs: object) -> DesktopScreenProvider:
    """A provider over the durable store, with a caller-owned workspace (so it survives)."""
    database, output = _paths(tmp_path)
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        db_path=database,
        output_dir=output,
        **kwargs,  # type: ignore[arg-type]  # one keyword per boundary, as tests need them
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _settle(provider: DesktopScreenProvider, *, limit: float = 20.0) -> None:
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the operation never finished")
        time.sleep(0.005)


def _run(provider: DesktopScreenProvider, period: Period = PERIOD) -> None:
    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=period)
    assert started.accepted is True
    _settle(provider)


def _count(tmp_path: Path, sql: str) -> int:
    """One number, read from the file by an independent connection."""
    database, _output = _paths(tmp_path)
    connection = sqlite3.connect(str(database))
    try:
        row = connection.execute(sql).fetchone()
    finally:
        connection.close()
    assert row is not None
    return int(row[0])


def _history(provider: DesktopScreenProvider) -> HistoryView:
    view = provider.query(ScreenName.HISTORY)
    assert isinstance(view, HistoryView)
    return view


def _staged(*, xlsx: int, diot: int, failed: str | None = None) -> PipelineRun:
    """A run whose own stage counters say what it generated — the fact the record reads."""
    reports: list[StageReport] = []
    if xlsx or diot:
        reports.append(
            StageReport(stage="export", counts=(("sheets", 9), ("rows", 2), ("files", xlsx)))
        )
        reports.append(
            StageReport(stage="diot", counts=(("rows", 2), ("files", diot), ("findings", 0)))
        )
    return PipelineRun(
        run_id=RUN_ID,
        flow=PipelineFlow.PROCESS,
        client_rfc=Rfc(DEMO_RFC),
        status=JobStatus.FAILED if failed is not None else JobStatus.COMPLETED,
        started_at=datetime(2026, 11, 10, tzinfo=UTC),
        period="2026-11",
        failed_stage=failed,
        per_stage=tuple(reports),
        finished_at=datetime(2026, 11, 10, 0, 1, tzinfo=UTC),
    )


def _record_with(
    tmp_path: Path, run: PipelineRun, *, files: tuple[str, ...] = ()
) -> tuple[ExportRecord, ...]:
    """The exports the screen would list for ``run``, over the real output directory."""
    database, output = _paths(tmp_path)
    output.mkdir(parents=True, exist_ok=True)
    for name in files:
        (output / name).write_bytes(b"report")
    provider = build_screen_provider(
        workdir=tmp_path / "source", db_path=database, output_dir=output
    )
    assert isinstance(provider, DesktopScreenProvider)
    try:
        record = provider._history_record(run)
        assert record is not None
        return record.exports
    finally:
        provider.close()


# --- what survives a restart -------------------------------------------------


def test_the_run_the_previous_launch_wrote_is_listed_by_the_next_one(tmp_path: Path) -> None:
    first = _provider(tmp_path)
    _run(first)
    first.close()

    second = _provider(tmp_path)
    try:
        view = _history(second)
        assert [record.run_id for record in view.records] == [RUN_ID]
        record = view.records[0]
        assert record.period == PERIOD
        assert record.client_rfc == DEMO_RFC
        assert record.outcome is OperationStatus.COMPLETED
        assert record.started_at is not None
        assert record.finished_at is not None
    finally:
        second.close()


def test_processing_and_accounting_results_are_rows_on_disk(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    _run(provider)
    provider.close()

    assert _count(tmp_path, "SELECT COUNT(*) FROM documents") >= 1
    assert _count(tmp_path, "SELECT COUNT(*) FROM journal_entries") >= 1
    assert _count(tmp_path, "SELECT COUNT(*) FROM journal_lines") >= 1
    assert _count(tmp_path, "SELECT COUNT(*) FROM posting_snapshot") >= 1
    assert _count(tmp_path, "SELECT COUNT(*) FROM contributor_profiles") >= 1
    assert _count(tmp_path, "SELECT COUNT(*) FROM pipeline_runs") == 1


def test_the_reports_the_run_generated_are_still_in_the_output_directory(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    _run(provider)
    listed = list(_history(provider).records[0].exports)
    provider.close()

    _database, output = _paths(tmp_path)
    assert output.is_dir()
    assert (output / XLSX).is_file(), "the workbook survives the window"
    assert XLSX in {export.file_name for export in listed}
    # Whatever the record lists as present is a file that is actually there, and vice versa.
    for export in listed:
        assert export.present is (output / export.file_name).is_file()


def test_a_second_provider_sees_the_reports_its_predecessor_wrote(tmp_path: Path) -> None:
    first = _provider(tmp_path)
    _run(first)
    first.close()

    second = _provider(tmp_path)
    try:
        assert XLSX in second._outputs()
    finally:
        second.close()


def test_a_repeated_run_of_one_period_updates_its_row_and_books_nothing_twice(
    tmp_path: Path,
) -> None:
    provider = _provider(tmp_path)
    _run(provider)
    postings = _count(tmp_path, "SELECT COUNT(*) FROM journal_entries")
    provider.close()

    again = _provider(tmp_path)
    try:
        _run(again)
        # Run identity is ``process-YYYY-MM``: the period *is* the identity, so a re-run is
        # the same row updated — not a second entry in the list.
        assert [record.run_id for record in _history(again).records] == [RUN_ID]
    finally:
        again.close()

    assert _count(tmp_path, "SELECT COUNT(*) FROM pipeline_runs") == 1
    assert _count(tmp_path, "SELECT COUNT(*) FROM journal_entries") == postings


def test_a_closed_provider_has_closed_its_connection(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    _run(provider)
    provider.close()

    with pytest.raises(sqlite3.ProgrammingError):
        provider.documents.get(Uuid("00000000-0000-4000-8000-000000000000"))


def test_a_history_read_during_a_run_never_sees_half_a_document(tmp_path: Path) -> None:
    """The lock, stated as the property it buys: no read lands inside a unit of work."""
    provider = _provider(tmp_path)
    seen: list[int] = []
    failures: list[BaseException] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                view = _history(provider)
            except BaseException as exc:  # noqa: BLE001 - the failure is the assertion
                failures.append(exc)
                return
            seen.append(sum(record.documents for record in view.records))

    thread = threading.Thread(target=reader, name="sat-test-history", daemon=True)
    thread.start()
    try:
        for _ in range(3):
            _run(provider)
    finally:
        stop.set()
        thread.join(10)
        provider.close()

    assert failures == []
    assert seen, "the reader never ran"
    # One document per run, and never a document the unit has not committed yet.
    assert set(seen) <= {0, 1}


# --- export attribution, per artifact type -----------------------------------


def test_a_run_that_failed_before_the_export_stage_claims_no_report(tmp_path: Path) -> None:
    """A generated both; B never reached export, so B claims neither — both stay listed."""
    exports = _record_with(
        tmp_path, _staged(xlsx=0, diot=0, failed="ingestion"), files=(XLSX, DIOT)
    )

    by_kind = {export.kind: export for export in exports}
    assert set(by_kind) == {"xlsx", "diot"}, "the earlier attempt's files are still there"
    assert all(export.present for export in exports)
    assert all(export.generated_by_this_run is False for export in exports)


def test_a_run_that_generated_only_the_workbook_owns_only_the_workbook(tmp_path: Path) -> None:
    """A generated both; B generated the workbook and not the DIOT: each keeps its own."""
    exports = _record_with(tmp_path, _staged(xlsx=1, diot=0), files=(XLSX, DIOT))
    by_kind = {export.kind: export for export in exports}

    assert by_kind["xlsx"].generated_by_this_run is True
    assert by_kind["diot"].generated_by_this_run is False
    assert by_kind["diot"].present is True, "the earlier DIOT is untouched and still offered"


def test_a_run_that_generated_both_owns_both(tmp_path: Path) -> None:
    exports = _record_with(tmp_path, _staged(xlsx=1, diot=1), files=(XLSX, DIOT))

    assert {export.kind for export in exports} == {"xlsx", "diot"}
    assert all(export.present is True for export in exports)
    assert all(export.generated_by_this_run is True for export in exports)


def test_a_report_whose_file_was_deleted_is_reported_missing(tmp_path: Path) -> None:
    """The run wrote it; the file is gone. The record says so instead of claiming it."""
    exports = _record_with(tmp_path, _staged(xlsx=1, diot=1), files=(DIOT,))
    by_kind = {export.kind: export for export in exports}

    assert by_kind["xlsx"].present is False
    assert by_kind["xlsx"].generated_by_this_run is True
    assert by_kind["diot"].present is True


def test_a_run_that_never_touched_the_export_claims_nothing_and_lists_nothing(
    tmp_path: Path,
) -> None:
    """No file and no counter: an empty output directory yields no export entries at all."""
    assert _record_with(tmp_path, _staged(xlsx=0, diot=0, failed="fiscal")) == ()


def test_the_export_entry_names_a_file_and_never_a_directory(tmp_path: Path) -> None:
    exports = _record_with(tmp_path, _staged(xlsx=1, diot=0), files=(XLSX,))

    assert [export.file_name for export in exports] == [XLSX]
    assert "/" not in exports[0].file_name
    assert str(tmp_path) not in exports[0].file_name


def test_a_real_run_that_fails_before_the_export_keeps_the_earlier_files_but_claims_none(
    tmp_path: Path,
) -> None:
    """The end-to-end form of the scenario: a real second attempt that never reaches export.

    The package's member escapes the extraction root, so the second run fails at ingestion —
    after the first one already wrote the workbook. The file must still be listed (it is
    there, and the user can open it) and the second run must not claim it.
    """
    first = _provider(tmp_path)
    _run(first)
    first.close()

    second = _provider(tmp_path, assets=_hostile_assets())
    try:
        _run(second)
        record = _history(second).records[0]
    finally:
        second.close()

    assert record.outcome is OperationStatus.FAILED
    assert record.detail == "ingestion"
    by_kind = {export.kind: export for export in record.exports}
    assert "xlsx" in by_kind, "the first run's workbook is still offered"
    assert by_kind["xlsx"].present is True
    assert by_kind["xlsx"].generated_by_this_run is False


def _hostile_assets() -> DemoAssets:
    """The demo's real inputs with one hostile member: extraction refuses it, for real."""
    assets = demo_assets.resolve()
    assert assets is not None
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../fuera.xml", b"<cfdi:Comprobante/>")
    content = buffer.getvalue()
    return replace(
        assets,
        package=Package(assets.package.package_id, content),
        manifest=replace(assets.manifest, sha256=sha256_hex(content)),
    )
