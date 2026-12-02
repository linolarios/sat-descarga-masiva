"""M6-DESKTOP-UI step 4: Historial is the run repository, not a list the screen kept.

The P1.1 provider answered history from a private list it appended to after a download —
a screen telling a story about work the application had not recorded. §7's ``PipelineRun``
is the record, so ``[H]`` reads those rows: what the orchestrator persisted, with the
counts the stages themselves wrote.

Two things that makes possible and that this module pins:

- a *failed* run is listed, with the stage it failed at, because the row exists;
- a download is **not** history. The Download flow writes no run in the desktop demo, and
  a row invented from its outcome would be exactly the invention this milestone forbids —
  so the download's result is asserted on its own report instead.

The demo's runs are in memory: the screen says ``no_runs`` when there are none and never
implies the list survived a restart.
"""

from __future__ import annotations

import io
import time
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
    OperationStatus,
    Period,
    ScreenAction,
    ScreenName,
    ScreenProvider,
    ScreenRequestError,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.demo_assets import DemoAssets
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.domain.model.results import Package
from sat_descarga_masiva.domain.model.source import sha256_hex

PERIOD = Period(2026, 11)
RUN_ID = "process-2026-11"


def _provider(tmp_path: Path, **kwargs: object) -> DesktopScreenProvider:
    provider = build_screen_provider(workdir=tmp_path / "source", **kwargs)  # type: ignore[arg-type]
    assert isinstance(provider, ScreenProvider)
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _settle(provider: DesktopScreenProvider, *, limit: float = 10.0) -> None:
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the operation never finished")
        time.sleep(0.005)


def _run(provider: DesktopScreenProvider) -> None:
    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    assert started.accepted is True
    _settle(provider)


def _hostile_assets() -> DemoAssets:
    """The demo's real inputs with one hostile member: extraction refuses it, for real.

    The manifest hashes *this* package, so the only thing wrong is the member path — which
    is exactly what §6a's traversal guard exists to refuse, and an ``ExtractionError`` is an
    expected operational failure rather than a defect.
    """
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


# --- the empty state is a real state ----------------------------------------


def test_history_is_empty_before_any_run(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    view = provider.query(ScreenName.HISTORY)

    assert view.records == ()
    assert view.record is None
    assert view.detail == "no_runs", "an empty list says why it is empty"


# --- the list is the repository ---------------------------------------------


def test_a_run_is_listed_with_the_counters_the_stages_wrote(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    _run(provider)
    view = provider.query(ScreenName.HISTORY)

    assert len(view.records) == 1
    record = view.records[0]
    assert record.run_id == RUN_ID
    assert record.period == PERIOD
    assert record.outcome is OperationStatus.COMPLETED
    assert record.documents == 1, "the fiscal stage parsed one document"
    assert record.packages == 1, "the ingestion stage retained one package"
    assert record.detail is None
    assert view.detail is None


def test_the_listed_row_is_the_row_the_orchestrator_persisted(tmp_path: Path) -> None:
    """The screen reads the repository; it does not keep a second copy of it."""
    provider = _provider(tmp_path)

    _run(provider)
    persisted = provider.runs.get(RUN_ID)
    listed = provider.query(ScreenName.HISTORY).records[0]

    assert persisted is not None
    assert listed.run_id == persisted.run_id
    counts = {report.stage: dict(report.counts) for report in persisted.per_stage}
    assert listed.documents == counts["fiscal"]["parsed"]
    assert listed.packages == counts["ingestion"]["packages"]
    assert listed.detail == persisted.failed_stage


def test_a_record_can_be_opened_out_of_the_list(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    _run(provider)
    view = provider.query(ScreenName.HISTORY, record=RUN_ID)

    assert view.record is not None
    assert view.record.run_id == RUN_ID
    assert view.records == (view.record,), "the list stays whole while one row is open"


def test_an_unknown_record_is_a_caller_error(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    _run(provider)

    with pytest.raises(ScreenRequestError):
        provider.query(ScreenName.HISTORY, record="process-1999-01")


# --- a failed run is a row, not a silence -----------------------------------


def test_a_failed_run_is_listed_with_the_stage_it_failed_at(tmp_path: Path) -> None:
    """A package whose member escapes the extraction root: a real stage failure, persisted."""
    provider = _provider(tmp_path, assets=_hostile_assets())

    _run(provider)
    report = provider.progress.report
    view = provider.query(ScreenName.HISTORY)

    assert report is not None and report.accepted is True, "the run came back; it failed"
    assert view.records, "a failed run is still a run"
    record = view.records[0]
    assert record.outcome is OperationStatus.FAILED
    assert record.detail == "ingestion"
    assert record.documents == 0


# --- the download is not history --------------------------------------------


def test_a_download_is_not_listed_as_a_process_run(tmp_path: Path) -> None:
    """The Download flow writes no ``PipelineRun`` in the demo, so it cannot be listed."""
    provider = _provider(tmp_path)

    started = provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, period=PERIOD)
    assert started.accepted is True
    _settle(provider)

    assert provider.progress.report is not None
    assert provider.progress.report.packages == 3, "the download's own report carries its result"
    view = provider.query(ScreenName.HISTORY)
    assert view.records == ()
    assert view.detail == "no_runs"
