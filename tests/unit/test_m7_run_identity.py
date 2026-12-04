"""M7: a Process run's identity is the taxpayer *and* the period — nothing is shared.

Before this module ``run_id`` was ``process-YYYY-MM``: the month alone. §7's run is one flow
execution *for one client*, and the repository upserts on ``run_id``, so two clients
processing the same month shared a primary key — the second client's run silently
overwrote the first client's history row, and the first taxpayer's documents were left
citing a run that now answered to someone else.

The identity is now ``process-{RFC}-{YYYY-MM}`` (:func:`process_run_id`). That keeps every
semantic the period-only id had and adds the fact it was missing:

- one record per taxpayer and period — re-processing that pair updates the row;
- two taxpayers never collide, so no History entry can be overwritten by another's run;
- the same taxpayer's re-run still books nothing twice, because the accounting identity
  never involved the run id in the first place.

The second half is compatibility. A database recorded under the old shape is corrected when
it is opened (:func:`upgrade_run_identities`), and only where the correction is *recorded*,
never guessed: an id's owner is read out of the row that holds it. Nothing is reconstructed
— a run row the old overwrite bug destroyed stays destroyed, and that taxpayer's documents
keep citing their own run instead of being handed to whichever row survived.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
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
from sat_descarga_masiva.domain.enums.catalog import Direction, ServiceType
from sat_descarga_masiva.domain.model.ledger import DownloadJob, JobStatus
from sat_descarga_masiva.domain.model.pipeline_run import (
    PipelineFlow,
    PipelineRun,
    StageReport,
    legacy_process_run_period,
    process_run_id,
)
from sat_descarga_masiva.domain.model.value_objects import RequestId, Rfc, Uuid
from sat_descarga_masiva.infrastructure.persistence.sqlite import (
    SCHEMA_VERSION,
    SqliteDownloadJobRepository,
    SqlitePipelineRunRepository,
    init_schema,
    open_database,
    upgrade_run_identities,
)

PERIOD = Period(2026, 11)
MONTH = "2026-11"
#: A second taxpayer: the RFC the demo's constancia does *not* name, and a real one by shape.
OTHER_RFC = "BBB020202BBB"

A_RUN = f"process-{DEMO_RFC}-{MONTH}"
B_RUN = f"process-{OTHER_RFC}-{MONTH}"
#: The shape every database recorded before this fix carries.
LEGACY = f"process-{MONTH}"

A_XLSX = f"{DEMO_RFC}_202611.xlsx"
B_XLSX = f"{OTHER_RFC}_202611.xlsx"
PROJECTED = Uuid(demo_assets.PROJECTED_UUID)
STAMP = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)

_RESOLVE: object = object()


def _paths(tmp_path: Path) -> tuple[Path, Path]:
    """The database and the report directory one launch would use, under ``tmp_path``."""
    root = tmp_path / "data"
    return root / "sat-descarga.sqlite3", root / "output"


@contextmanager
def _launch(
    tmp_path: Path,
    *,
    rfc: str = DEMO_RFC,
    assets: object = _RESOLVE,
) -> Iterator[DesktopScreenProvider]:
    """One launch of the application over this test's database, closed on exit.

    Closed rather than left open on purpose: "the record survived" and "the other taxpayer's
    record is untouched" are claims about the *file*, so each reading is a fresh launch.
    """
    database, output = _paths(tmp_path)
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        db_path=database,
        output_dir=output,
        rfc=rfc,
        **({} if assets is _RESOLVE else {"assets": assets}),  # type: ignore[arg-type]
    )
    assert isinstance(provider, DesktopScreenProvider)
    try:
        yield provider
    finally:
        provider.close()


def _settle(provider: DesktopScreenProvider, *, limit: float = 20.0) -> None:
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the process operation never finished")
        time.sleep(0.005)


def _run(provider: DesktopScreenProvider, period: Period = PERIOD) -> None:
    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=period)
    assert started.accepted is True
    _settle(provider)


def _history(provider: DesktopScreenProvider) -> HistoryView:
    view = provider.query(ScreenName.HISTORY)
    assert isinstance(view, HistoryView)
    return view


def _second_taxpayer() -> DemoAssets:
    """The demo's package for another taxpayer: the identity is B, the evidence is still A's.

    That is enough for a real second run: onboarding is the one stage that compares the three
    RFCs, so this run is refused *there* — by the real three-way check, not by a stub — and
    the row it leaves behind is B's own. A refused attempt is still a run for the period,
    which is exactly what must not land on A's record.
    """
    assets = demo_assets.resolve()
    assert assets is not None
    return replace(assets, client_rfc=Rfc(OTHER_RFC))


def _rows(tmp_path: Path, sql: str, parameters: Sequence[object] = ()) -> list[sqlite3.Row]:
    """Read the file by an independent connection: "on disk" means "in the file"."""
    database, _output = _paths(tmp_path)
    connection = sqlite3.connect(str(database))
    try:
        connection.row_factory = sqlite3.Row
        return connection.execute(sql, parameters).fetchall()
    finally:
        connection.close()


def _count(tmp_path: Path, table: str) -> int:
    rows = _rows(tmp_path, f"SELECT COUNT(*) AS n FROM {table}")
    return int(rows[0]["n"])


def _job(*, pipeline_run_id: str | None) -> DownloadJob:
    """One ledger job, as the M1 flow would have written it."""
    return DownloadJob(
        job_id="job-1",
        client_rfc=Rfc(DEMO_RFC),
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_id=RequestId("4e80345d-917f-40bb-a98f-4a73939353c5"),
        query_start=STAMP,
        query_end=STAMP,
        policy_version=1,
        status=JobStatus.COMPLETED,
        created_at=STAMP,
        pipeline_run_id=pipeline_run_id,
    )


def _legacy_run(
    *, client_rfc: str = DEMO_RFC, run_id: str = LEGACY, period: str | None = MONTH
) -> PipelineRun:
    """A run row exactly as a pre-fix build recorded it: the id names only the month."""
    return PipelineRun(
        run_id=run_id,
        flow=PipelineFlow.PROCESS,
        client_rfc=Rfc(client_rfc),
        status=JobStatus.COMPLETED,
        started_at=STAMP,
        period=period,
        per_stage=(
            StageReport(stage="fiscal", counts=(("parsed", 1), ("quarantined", 1))),
            StageReport(stage="export", counts=(("files", 1),)),
        ),
        finished_at=STAMP,
    )


_INSERT_DOCUMENT = """
INSERT INTO documents (
    uuid, contributor_rfc, perspective, tipo, version, moneda, emisor_rfc, receptor_rfc,
    source_hash, first_seen_at, last_seen_at, last_run_id
) VALUES (?, ?, 'recibido', 'I', '4.0', 'MXN', ?, ?, ?, ?, ?, ?)
"""

_INSERT_JOB = """
INSERT INTO download_jobs (
    job_id, client_rfc, service, direction, request_id, query_start, query_end,
    policy_version, status, created_at, completed_at, pipeline_run_id
) VALUES (?, ?, 'cfdi', 'recibidos', ?, ?, ?, 1, ?, ?, NULL, ?)
"""


def _legacy_database(
    tmp_path: Path,
    *,
    runs: Sequence[PipelineRun] = (),
    documents: Sequence[tuple[str, str, str]] = (),
    jobs: Sequence[tuple[str, str, str]] = (),
) -> Path:
    """A database as a pre-fix build left it: run ids by period, documents citing them.

    Written with ``init_schema`` and the adapters' own SQL, *not* ``open_database``, because
    the repair is exactly what this fixture must not have happened yet. ``documents`` and
    ``jobs`` are ``(id, client_rfc, legacy run id)`` triples.
    """
    database, _output = _paths(tmp_path)
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(database))
    try:
        init_schema(connection)
        runs_store = SqlitePipelineRunRepository(connection)
        for run in runs:
            runs_store.save(run)
        for uuid, contributor, run_id in documents:
            connection.execute(
                _INSERT_DOCUMENT,
                (
                    Uuid(uuid).value,
                    contributor,
                    "EMI010101EM1",
                    contributor,
                    "a" * 64,
                    STAMP.isoformat(),
                    STAMP.isoformat(),
                    run_id,
                ),
            )
        for job_id, client, run_id in jobs:
            connection.execute(
                _INSERT_JOB,
                (
                    job_id,
                    client,
                    "4e80345d-917f-40bb-a98f-4a73939353c5",
                    STAMP.isoformat(),
                    STAMP.isoformat(),
                    JobStatus.COMPLETED.value,
                    STAMP.isoformat(),
                    run_id,
                ),
            )
        connection.commit()
    finally:
        connection.close()
    return database


# --- the identity itself ----------------------------------------------------


def test_the_run_id_names_the_taxpayer_and_the_month() -> None:
    assert process_run_id(Rfc(DEMO_RFC), MONTH) == f"process-{DEMO_RFC}-{MONTH}"


def test_two_taxpayers_never_share_a_run_id() -> None:
    """The whole point: the month is the same, the identity is not."""
    assert process_run_id(Rfc(DEMO_RFC), MONTH) != process_run_id(Rfc(OTHER_RFC), MONTH)


def test_the_legacy_shape_is_recognised_and_nothing_else_is() -> None:
    assert legacy_process_run_period(LEGACY) == MONTH
    assert legacy_process_run_period(f"process-{DEMO_RFC}-{MONTH}") is None
    assert legacy_process_run_period("process-2026-13") is None
    assert legacy_process_run_period("run-2026-11") is None


# --- two taxpayers, one period, one database --------------------------------


def test_two_taxpayers_processing_one_period_produce_independent_records(tmp_path: Path) -> None:
    """The scenario the period-only id could not survive: B's run lands on B's row."""
    with _launch(tmp_path) as a:
        _run(a)
    with _launch(tmp_path, rfc=OTHER_RFC, assets=_second_taxpayer()) as b:
        _run(b)
        b_view = _history(b)
    with _launch(tmp_path) as a:
        a_view = _history(a)
        assert a.runs.get(A_RUN) is not None
        assert a.runs.get(B_RUN) is not None, "B's run is a row of the same database"
        assert len(a_view.records) == 1, "and it is not in this client's History"

    assert [record.run_id for record in a_view.records] == [A_RUN]
    assert [record.run_id for record in b_view.records] == [B_RUN]
    # B's attempt is refused at onboarding by the real three-way check: the demo ships the
    # evidence of one taxpayer. A refused attempt is still that taxpayer's run for the period,
    # which is exactly what must not land on A's record.
    assert b_view.records[0].client_rfc == OTHER_RFC
    assert b_view.records[0].outcome is OperationStatus.FAILED
    assert _count(tmp_path, "pipeline_runs") == 2, "two rows, one per taxpayer"
    stored = {row["run_id"] for row in _rows(tmp_path, "SELECT run_id FROM pipeline_runs")}
    assert stored == {A_RUN, B_RUN}


def test_a_second_taxpayers_run_leaves_the_first_ones_record_untouched(tmp_path: Path) -> None:
    with _launch(tmp_path) as a:
        _run(a)
    with _launch(tmp_path) as a:
        before = _history(a).records

    with _launch(tmp_path, rfc=OTHER_RFC, assets=_second_taxpayer()) as b:
        _run(b)

    with _launch(tmp_path) as a:
        after = _history(a).records

    assert before == after, "B's attempt changed nothing A had recorded"
    assert before[0].outcome is OperationStatus.COMPLETED
    assert before[0].client_rfc == DEMO_RFC


def test_reprocessing_a_taxpayer_updates_only_that_taxpayers_row(tmp_path: Path) -> None:
    """One row per taxpayer-month: the second attempt moves it, it does not add one."""
    with _launch(tmp_path) as a:
        _run(a)
    with _launch(tmp_path, rfc=OTHER_RFC, assets=_second_taxpayer()) as b:
        _run(b)
        b_before = _history(b).records
    with _launch(tmp_path) as a:
        first = _history(a).records[0]
        _run(a)
        second = _history(a).records

    assert len(second) == 1, "A re-processed one month into one row"
    assert second[0].run_id == first.run_id == A_RUN
    assert _count(tmp_path, "pipeline_runs") == 2, "still one row per taxpayer, not per attempt"
    with _launch(tmp_path, rfc=OTHER_RFC) as b:
        assert _history(b).records == b_before, "A's re-run is invisible to B"


def test_documents_record_the_run_of_their_own_taxpayer(tmp_path: Path) -> None:
    with _launch(tmp_path) as a:
        _run(a)
        record = a.documents.get(PROJECTED)

    assert record is not None
    assert record.contributor_rfc == Rfc(DEMO_RFC)
    assert record.last_run_id == A_RUN
    assert record.last_run_id != LEGACY


def test_a_download_job_keeps_the_taxpayer_scoped_run_it_was_given(tmp_path: Path) -> None:
    """No flow in this application sets the link yet; the column still round-trips one."""
    database, _output = _paths(tmp_path)
    connection = open_database(database)
    try:
        repository = SqliteDownloadJobRepository(connection)
        job = _job(pipeline_run_id=A_RUN)
        repository.save(job)
        stored = repository.get(job.job_id)
    finally:
        connection.close()

    assert stored is not None
    assert stored.client_rfc == Rfc(DEMO_RFC)
    assert stored.pipeline_run_id == A_RUN


def test_a_rerun_books_nothing_twice(tmp_path: Path) -> None:
    with _launch(tmp_path) as a:
        _run(a)
    entries = _count(tmp_path, "journal_entries")
    lines = _count(tmp_path, "journal_lines")

    with _launch(tmp_path, rfc=OTHER_RFC, assets=_second_taxpayer()) as b:
        _run(b)
    with _launch(tmp_path) as a:
        _run(a)

    assert entries >= 1, "the first run booked what §8 said to book"
    assert (_count(tmp_path, "journal_entries"), _count(tmp_path, "journal_lines")) == (
        entries,
        lines,
    )


def test_each_taxpayer_owns_only_the_reports_named_for_it(tmp_path: Path) -> None:
    """Export ownership is per taxpayer: A's record never claims B's file, or vice versa."""
    with _launch(tmp_path) as a:
        _run(a)
    with _launch(tmp_path, rfc=OTHER_RFC, assets=_second_taxpayer()) as b:
        _run(b)
    _database, output = _paths(tmp_path)
    (output / B_XLSX).write_bytes(b"another taxpayer's report")

    with _launch(tmp_path) as a:
        a_exports = {export.file_name for export in _history(a).records[0].exports}
    with _launch(tmp_path, rfc=OTHER_RFC) as b:
        b_record = _history(b).records[0]

    assert A_XLSX in a_exports
    assert B_XLSX not in a_exports, "a file another taxpayer's name owns is not A's export"
    assert [(export.file_name, export.generated_by_this_run) for export in b_record.exports] == [
        (B_XLSX, False)
    ], "B lists the file under its own name, and claims nothing it did not write"


# --- databases recorded under the old shape ---------------------------------


def test_a_single_taxpayer_database_still_lists_its_run(tmp_path: Path) -> None:
    """The common upgrade: one client, some months, ids that never named it."""
    _legacy_database(tmp_path, runs=[_legacy_run()])

    with _launch(tmp_path) as a:
        assert a.runs.get(LEGACY) is None, "the row answers to its taxpayer now"
        view = _history(a)

    assert [record.run_id for record in view.records] == [A_RUN]
    record = view.records[0]
    assert record.client_rfc == DEMO_RFC
    assert record.period == PERIOD
    assert record.outcome is OperationStatus.COMPLETED
    assert record.documents == 1, "the counters the old run recorded are still its own"
    exports = {export.kind: export for export in record.exports}
    assert exports["xlsx"].generated_by_this_run is True, "its own export counter says so"
    assert exports["xlsx"].present is False, "the file it wrote is not in this directory"


def test_the_repair_changes_no_schema_version(tmp_path: Path) -> None:
    """A value correction, not a migration: the file still describes the same structure."""
    database = _legacy_database(tmp_path, runs=[_legacy_run()])

    connection = open_database(database)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    finally:
        connection.close()

    assert version == SCHEMA_VERSION == 6


def test_a_legacy_document_keeps_citing_its_own_taxpayers_run(tmp_path: Path) -> None:
    _legacy_database(
        tmp_path,
        runs=[_legacy_run()],
        documents=[(demo_assets.PROJECTED_UUID, DEMO_RFC, LEGACY)],
        jobs=[("job-1", DEMO_RFC, LEGACY)],
    )

    with _launch(tmp_path) as a:
        record = a.documents.get(PROJECTED)

    assert record is not None and record.last_run_id == A_RUN
    job = _rows(tmp_path, "SELECT pipeline_run_id FROM download_jobs WHERE job_id = 'job-1'")
    assert job[0]["pipeline_run_id"] == A_RUN


def test_a_destroyed_run_is_never_charged_to_the_taxpayer_who_replaced_it(tmp_path: Path) -> None:
    """The overwrite bug's wreckage: only B's row survived, and A's evidence is still A's.

    A processed November, then B's run hit the same primary key and replaced A's row. The
    repair can only re-key what exists, so B's row becomes B's. A's document must keep
    pointing at *A's* run — a run this database no longer has — rather than being handed to
    the row that happened to survive. A dangling reference to the right taxpayer is the
    honest outcome; A's History stays empty because that run is not there to list.
    """
    _legacy_database(
        tmp_path,
        runs=[_legacy_run(client_rfc=OTHER_RFC)],
        documents=[(demo_assets.PROJECTED_UUID, DEMO_RFC, LEGACY)],
        jobs=[("job-1", DEMO_RFC, LEGACY)],
    )
    stored = "SELECT run_id FROM pipeline_runs"
    assert {row["run_id"] for row in _rows(tmp_path, stored)} == {LEGACY}, "not yet opened"

    connection = open_database(_paths(tmp_path)[0])
    connection.close()
    with _launch(tmp_path) as a:
        a_view = _history(a)
    with _launch(tmp_path, rfc=OTHER_RFC) as b:
        b_view = _history(b)

    assert {row["run_id"] for row in _rows(tmp_path, stored)} == {B_RUN}
    assert _rows(tmp_path, "SELECT last_run_id FROM documents")[0]["last_run_id"] == A_RUN
    assert (
        _rows(tmp_path, "SELECT pipeline_run_id FROM download_jobs")[0]["pipeline_run_id"] == A_RUN
    )
    assert a_view.records == () and a_view.detail == "no_runs", "A's lost run is not invented"
    assert [record.run_id for record in b_view.records] == [B_RUN]


def test_an_inconsistent_legacy_row_is_preserved_verbatim(tmp_path: Path) -> None:
    """The id's month and the row's own period disagree: no re-dating, no guessing."""
    _legacy_database(tmp_path, runs=[_legacy_run(period="2025-01")])

    with _launch(tmp_path) as a:
        view = _history(a)

    stored = {row["run_id"] for row in _rows(tmp_path, "SELECT run_id FROM pipeline_runs")}
    assert stored == {LEGACY}
    assert [record.run_id for record in view.records] == [LEGACY]
    assert view.records[0].period == Period(2025, 1), "the row's own period still dates it"


def test_a_row_whose_owner_is_not_an_rfc_is_left_alone(tmp_path: Path) -> None:
    """An owner this database cannot name is not an owner it may invent."""
    database = _legacy_database(tmp_path, runs=[_legacy_run()])
    connection = sqlite3.connect(str(database))
    try:
        connection.execute("UPDATE pipeline_runs SET client_rfc = '' WHERE run_id = ?", (LEGACY,))
        connection.commit()
    finally:
        connection.close()

    connection = open_database(database)
    connection.close()
    with _launch(tmp_path) as a:
        view = _history(a)

    stored = {row["run_id"] for row in _rows(tmp_path, "SELECT run_id FROM pipeline_runs")}
    assert stored == {LEGACY}
    assert view.records == (), "no configured taxpayer is that row's owner"


def test_reopening_the_database_rekeys_nothing_twice(tmp_path: Path) -> None:
    database = _legacy_database(
        tmp_path,
        runs=[_legacy_run()],
        documents=[(demo_assets.PROJECTED_UUID, DEMO_RFC, LEGACY)],
    )

    first = open_database(database)
    try:
        assert upgrade_run_identities(first) == 0, "the first open already did the work"
        once = sorted(row["run_id"] for row in first.execute("SELECT run_id FROM pipeline_runs"))
    finally:
        first.close()

    second = open_database(database)
    try:
        assert upgrade_run_identities(second) == 0
        twice = sorted(row["run_id"] for row in second.execute("SELECT run_id FROM pipeline_runs"))
        cited = second.execute("SELECT last_run_id FROM documents").fetchone()[0]
    finally:
        second.close()

    assert once == twice == [A_RUN]
    assert cited == A_RUN


def test_a_legacy_row_never_displaces_a_row_that_already_names_its_taxpayer(tmp_path: Path) -> None:
    """Two builds wrote this file: nothing is deleted, and nothing is overwritten.

    Unreachable through a supported path — opening a pre-fix file repairs it before anything
    can write — but reachable by running an old build against an upgraded one, so the repair
    leaves both rows standing rather than resolve the duplicate by destroying a record. The
    duplicate is the old build's doing and stays visible.
    """
    _legacy_database(tmp_path, runs=[_legacy_run(), _legacy_run(run_id=A_RUN)])

    connection = open_database(_paths(tmp_path)[0])
    try:
        assert upgrade_run_identities(connection) == 0
        ids = {row["run_id"] for row in connection.execute("SELECT run_id FROM pipeline_runs")}
    finally:
        connection.close()

    assert ids == {LEGACY, A_RUN}


def test_the_repair_leaves_the_ledger_untouched(tmp_path: Path) -> None:
    """Accounting facts never carry a run id, so re-keying one cannot move a posting."""
    with _launch(tmp_path) as a:
        _run(a)
    entries = _count(tmp_path, "journal_entries")
    lines = _count(tmp_path, "journal_lines")
    assert entries >= 1

    # Rewind this launch's ids to the pre-fix shape, as an older build would have left them.
    database, _output = _paths(tmp_path)
    connection = sqlite3.connect(str(database))
    try:
        connection.execute("UPDATE pipeline_runs SET run_id = ?", (LEGACY,))
        connection.execute("UPDATE documents SET last_run_id = ?", (LEGACY,))
        connection.commit()
    finally:
        connection.close()

    with _launch(tmp_path) as a:
        view = _history(a)

    assert [record.run_id for record in view.records] == [A_RUN]
    assert (_count(tmp_path, "journal_entries"), _count(tmp_path, "journal_lines")) == (
        entries,
        lines,
    )
