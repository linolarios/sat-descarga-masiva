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

import sqlite3
import time
from pathlib import Path

from fixtures.package_builder import build_package_bytes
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
from support.installation import build_installation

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
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _run(provider: DesktopScreenProvider, period: Period) -> None:
    view = provider.query(ScreenName.PROCESS)
    assert isinstance(view, ProcessView)
    assert period in view.periods, (period, view.periods)
    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=period)
    assert started.accepted is True
    deadline = time.monotonic() + 60.0
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:  # pragma: no cover - a hang, not a failure
            raise AssertionError("the run never finished")
        time.sleep(0.01)


def _counts(provider: DesktopScreenProvider) -> dict[str, dict[str, int]]:
    report = provider.progress.report
    assert report is not None
    return {stage.stage: dict(stage.counts) for stage in report.stages}


def _documents(root: Path) -> dict[str, str]:
    """Every projection row on disk: ``uuid -> contributor``, read from the database itself."""
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        rows = conn.execute("SELECT uuid, contributor_rfc FROM documents").fetchall()
    return {uuid: rfc for uuid, rfc in rows}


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

        _run(provider, NOVEMBER)
        counts = _counts(provider)
        assert counts["fiscal"]["parsed"] == 1
        assert counts["fiscal"]["out_of_period"] == 1, "October's document was left out"
        assert _documents(root) == {NOV_UUID: RFC}
        assert (root / "output" / f"{RFC}_202611.xlsx").is_file()

        # The same month twice is the same books: the second run adds no row.
        _run(provider, NOVEMBER)
        assert _documents(root) == {NOV_UUID: RFC}

        # And October's run books October's document, leaving November's row alone.
        _run(provider, OCTOBER)
        assert _counts(provider)["fiscal"]["parsed"] == 1
        assert _documents(root) == {NOV_UUID: RFC, OCT_UUID: RFC}
        assert (root / "output" / f"{RFC}_202610.xlsx").is_file()
    finally:
        provider.close()


def test_a_month_nobody_downloaded_is_not_offered_and_changes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    _seed(root, NOVEMBER, uuid=NOV_UUID, day="05")
    provider = _provider(tmp_path, root)
    try:
        _run(provider, NOVEMBER)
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
        _run(provider, NOVEMBER)
        written = workbook.read_bytes()
        assert written, "the first run produced the month's workbook"

        for xml in (root / RFC / "source").glob("extracted/**/*.xml"):
            xml.unlink()
        _seed(root, DECEMBER, uuid="5E80345D-917F-40BB-A98F-4A73939353C5", day="04")
        _provider(tmp_path, root)  # a fresh launch sees the new evidence, not the deleted files
        _run(provider, NOVEMBER)

        report = provider.progress.report
        assert report is not None
        assert report.status == "failed"
        assert report.failed_stage == "fiscal"
        stages = [stage.stage for stage in report.stages]
        assert stages == ["onboarding", "fiscal"], "no accounting, no export, no DIOT"
        counts = dict(report.stages[-1].counts)
        assert counts["parsed"] == 0
        assert counts["out_of_period"] == 1, "December's document is not November's"
        assert workbook.read_bytes() == written, "the failed run did not rewrite the workbook"
    finally:
        provider.close()
