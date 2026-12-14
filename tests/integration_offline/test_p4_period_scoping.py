"""§7/§8a, end to end: a month's run books that month's documents and no others.

The defect this covers was silent and expensive: ``[P]`` named a period, the period selected
nothing, and every extracted CFDI in the folder went into the run — December's invoices into
November's journal, November's workbook and November's DIOT. Nothing looked wrong; the totals
were simply for a different month than the one on the screen.

What a run must now satisfy, over two real packages on disk:

- the run for November posts November's document and leaves October's alone — the out-of-period
  one is not parsed, not projected, not in ``documents`` and not in the ledger;
- the run's own fiscal report says how many it left out (``out_of_period``), so the exclusion is
  visible rather than implied by a smaller total;
- each month's workbook exists on its own and the earlier month's rows are untouched by the
  later run;
- the picture holds through the provider (a real ``[P]``), not only through the use case.

The SAT gateway and the folder picker are the only doubles.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from pathlib import Path

from fixtures.package_builder import build_package_bytes
from sat_descarga_masiva.application.ports.desktop_progress import OperationReport
from sat_descarga_masiva.application.ports.desktop_screens import (
    Period,
    ProcessView,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.composition.seed_evidence import seed
from sat_descarga_masiva.domain.model.pipeline_run import process_run_id
from sat_descarga_masiva.domain.model.value_objects import Rfc
from support.installation import build_installation, seed_launch

RFC = "AAA010101AAA"
NOVEMBER = Period(2026, 11)
OCTOBER = Period(2026, 10)
DECEMBER = Period(2026, 12)

#: ``Uuid`` normalizes case, and the projection stores that normalized form.
NOV_UUID = "123E4567-E89B-12D3-A456-426614174000"
OCT_UUID = "4E80345D-917F-40BB-A98F-4A73939353C5"


def _seed(root: Path, period: Period, *, uuid: str, day: str) -> None:
    """One package per month, built for that month and that identity (§6)."""
    package = root.parent / f"evidencia-{period.year}-{period.month:02d}.zip"
    package.write_bytes(
        build_package_bytes(
            ("cfdi_tfd_4_0.xml",),
            fecha=f"{period.year:04d}-{period.month:02d}-{day}T10:00:00",
            uuid=uuid,
        )
    )
    month = f"{period.year:04d}-{period.month:02d}"
    assert seed(root, RFC, package, period=month) >= 1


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


def _press_run(provider: DesktopScreenProvider, period: Period) -> OperationReport:
    """Press Enter on ``[P]`` for ``period``, wait for the run, and answer its report.

    Nothing is asserted about the outcome: a caller that *expects* a failure needs the report as
    it is. ``_run`` is the version that also requires the run to have completed.
    """
    view = provider.query(ScreenName.PROCESS)
    assert isinstance(view, ProcessView)
    assert period in view.periods, (period, view.periods)
    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=period)
    assert started.accepted is True, started.detail
    deadline = time.monotonic() + 60.0
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:  # pragma: no cover - a hang, not a failure
            raise AssertionError("the run never finished")
        time.sleep(0.01)
    report = provider.progress.report
    assert report is not None
    return report


def _run(provider: DesktopScreenProvider, root: Path, period: Period) -> OperationReport:
    """Run ``period`` and require it to complete, or say why it did not.

    The wait is on the provider's own progress slot and the report is read once, from that same
    object, so nothing here can see a stale report from an earlier run. The outcome is asserted
    *here* rather than three lines later: a run that failed is a failure of this call, and the
    message carries the reason the run recorded — its failure detail, its stages, and the
    ``pipeline_runs`` row it persisted — instead of leaving a later ``KeyError: 'fiscal'`` to
    stand in for "the run did not get that far". No report is invented: an absent stage stays
    absent, and :func:`_counts` refuses to pretend otherwise.
    """
    report = _press_run(provider, period)
    assert report.status == "completed", _why(root, period, report)
    return report


def _why(root: Path, period: Period, report: OperationReport) -> str:
    """Everything a failing run can say about itself, for one assertion message."""
    stages = [(stage.stage, dict(stage.counts), stage.message) for stage in report.stages]
    return (
        f"the {period.year}-{period.month:02d} run did not complete: "
        f"detail={report.detail!r} failed_stage={report.failed_stage!r} "
        f"stages={stages!r} "
        f"persisted={_persisted(root, period)!r} "
        f"documents={_documents(root)!r}"
    )


def _persisted(root: Path, period: Period) -> dict[str, object]:
    """The ``pipeline_runs`` row this period records — read from the database, not remembered."""
    month = f"{period.year:04d}-{period.month:02d}"
    with contextlib.closing(sqlite3.connect(root / "sat-descarga.sqlite3")) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT status, failed_stage, per_stage_json FROM pipeline_runs WHERE run_id = ?",
            (process_run_id(Rfc(RFC), month),),
        ).fetchone()
    if row is None:
        return {"run_id": process_run_id(Rfc(RFC), month), "record": None}
    return {
        "run_id": process_run_id(Rfc(RFC), month),
        "status": row["status"],
        "failed_stage": row["failed_stage"],
        "per_stage": [
            (stage["stage"], dict(stage.get("counts") or []), stage.get("message"))
            for stage in json.loads(row["per_stage_json"])
        ],
    }


def _counts(report: OperationReport) -> dict[str, dict[str, int]]:
    """The report's stage counters, and a refusal to answer for a stage that did not run."""
    counts = {stage.stage: dict(stage.counts) for stage in report.stages}
    assert "fiscal" in counts, (
        "the run reported no fiscal stage, so nothing about this period's documents was "
        f"established: stages={[(stage.stage, stage.message) for stage in report.stages]!r} "
        f"detail={report.detail!r} failed_stage={report.failed_stage!r}"
    )
    return counts


def _documents(root: Path) -> dict[str, str]:
    """Every projection row on disk: ``uuid -> contributor``, read from the database itself."""
    with contextlib.closing(sqlite3.connect(root / "sat-descarga.sqlite3")) as conn:
        rows = conn.execute("SELECT uuid, contributor_rfc FROM documents").fetchall()
    return {uuid: rfc for uuid, rfc in rows}


def _ledger(root: Path) -> dict[str, str]:
    """Every recorded entry: ``entry_key -> posting state``, straight from the journal table."""
    with contextlib.closing(sqlite3.connect(root / "sat-descarga.sqlite3")) as conn:
        rows = conn.execute("SELECT entry_key, posting_state FROM journal_entries").fetchall()
    return {key: state for key, state in rows}


def test_a_months_run_books_that_month_and_never_the_other(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    _seed(root, NOVEMBER, uuid=NOV_UUID, day="05")
    _seed(root, OCTOBER, uuid=OCT_UUID, day="09")

    # Both months are on offer, because both are this taxpayer's evidence.
    provider = _provider(tmp_path, root)
    try:
        view = provider.query(ScreenName.PROCESS)
        assert isinstance(view, ProcessView)
        assert set(view.periods) == {NOVEMBER, OCTOBER}

        counts = _counts(_run(provider, root, NOVEMBER))
        assert counts["fiscal"]["parsed"] == 1
        assert counts["fiscal"]["out_of_period"] == 1, "October's document was left out"
        assert _documents(root) == {NOV_UUID: RFC}
        assert (root / "output" / f"{RFC}_202611.xlsx").is_file()
        november = _persisted(root, NOVEMBER)
        assert november["status"] == "completed"
        assert november["failed_stage"] is None
        ledger_after_november = _ledger(root)
        assert len(ledger_after_november) == 1

        # The same month twice is the same books: same run row, same ledger, same documents.
        _counts(_run(provider, root, NOVEMBER))
        assert _documents(root) == {NOV_UUID: RFC}
        assert _persisted(root, NOVEMBER) == november, "the rerun wrote the same row, not a new one"
        assert _ledger(root) == ledger_after_november, "and the same entry"

        # And October's run books October's document, leaving November's facts untouched.
        counts = _counts(_run(provider, root, OCTOBER))
        assert counts["fiscal"]["parsed"] == 1
        assert counts["fiscal"]["out_of_period"] == 1, "November's document was left out"
        assert _documents(root) == {NOV_UUID: RFC, OCT_UUID: RFC}
        assert (root / "output" / f"{RFC}_202610.xlsx").is_file()
        october = _persisted(root, OCTOBER)
        assert october["status"] == "completed"
        assert october["run_id"] != november["run_id"], "one row per taxpayer and period"
        assert _persisted(root, NOVEMBER) == november, (
            "November's row is unchanged by October's run"
        )
        assert len(_ledger(root)) == 2, "one entry per document; the first one is still there"
        assert set(_ledger(root)) > set(ledger_after_november)

        # Rerunning October is idempotent too.
        _counts(_run(provider, root, OCTOBER))
        assert _persisted(root, OCTOBER) == october
        assert _documents(root) == {NOV_UUID: RFC, OCT_UUID: RFC}, "still two documents"
    finally:
        provider.close()


def test_a_month_nobody_downloaded_is_not_offered_and_changes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    _seed(root, NOVEMBER, uuid=NOV_UUID, day="05")
    provider = _provider(tmp_path, root)
    try:
        _run(provider, root, NOVEMBER)
        before = _documents(root)

        view = provider.query(ScreenName.PROCESS)
        assert isinstance(view, ProcessView)
        assert DECEMBER not in view.periods
        assert _documents(root) == before
        assert not (root / "output" / f"{RFC}_202612.xlsx").exists()
    finally:
        provider.close()


def test_a_failed_run_leaves_the_earlier_report_untouched(tmp_path: Path) -> None:
    """A failed fiscal stage writes nothing, so the file on disk stays the earlier run's.

    This is the "stale output" rule, stated as a fact rather than a promise: the workbook is
    byte-identical after the failed attempt (so nothing silently rewrote it from a ledger this
    run never established), and the failed run reports no export stage at all.

    The failure is the realistic one: the month's own evidence has been moved away while another
    month's is present, so the run finds artifacts and none of them belongs to November.
    """
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    _seed(root, NOVEMBER, uuid=NOV_UUID, day="05")
    provider = _provider(tmp_path, root)
    workbook = root / "output" / f"{RFC}_202611.xlsx"
    try:
        _run(provider, root, NOVEMBER)
        written = workbook.read_bytes()
        assert written, "the first run produced the month's workbook"

        for xml in (root / RFC / "source").glob("extracted/**/*.xml"):
            xml.unlink()
        _seed(root, DECEMBER, uuid="5E80345D-917F-40BB-A98F-4A73939353C5", day="04")
        _provider(tmp_path, root)  # a fresh launch sees the new evidence, not the deleted files
        report = _press_run(provider, NOVEMBER)

        assert report.status == "failed"
        assert report.failed_stage == "fiscal"
        stages = [stage.stage for stage in report.stages]
        assert stages == ["fiscal"], "no accounting, no export, no DIOT"
        counts = dict(report.stages[-1].counts)
        assert counts["parsed"] == 0
        assert counts["out_of_period"] == 1, "December's document is not November's"
        assert workbook.read_bytes() == written, "the failed run did not rewrite the workbook"
    finally:
        provider.close()
