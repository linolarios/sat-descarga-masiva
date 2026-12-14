"""M6-DESKTOP-UI step 9: the Process screen dispatches the real orchestrator, and nothing else.

Until now ``[P]`` answered ``process_unavailable``: the screen refused because no use case stood
behind it. This module pins what replaces that refusal — and pins the *absence* of the two
things a provider must never do:

- it never sequences a stage. One ``run`` call reaches the orchestrator per accepted action,
  with the committed demo package, its manifest, the constancia bytes and the certificate RFC;
- it never classifies an application exception. A `SatClientError`, a writer bug or any other
  defect is the orchestrator's business: the provider reports "the operation failed" and
  everything else it shows is copied from the ``PipelineRun`` the orchestrator returned.

A missing contributor profile is *not* a reason to disable the screen: onboarding is part of the
run, so the first operation is the one that creates it. Only missing assets disable it, and then
the view says so.
"""

from __future__ import annotations

import inspect
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import (
    Period,
    ProcessView,
    ScreenAction,
    ScreenName,
    ScreenRequestError,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_RFC,
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.domain.errors import MappingNotConfigured
from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.pipeline_run import PipelineFlow, PipelineRun, StageReport
from sat_descarga_masiva.domain.model.value_objects import Rfc
from support.installation import build_installation, seed_profiles

PERIOD = Period(2026, 11)
#: §7's run identity: the taxpayer *and* the month, so two clients never share a row.
RUN_ID = f"process-{DEMO_RFC}-2026-11"


_WORKDIR: list[Path] = []


@pytest.fixture(autouse=True)
def _hermetic_workdir(tmp_path: Path) -> None:
    """Every provider built here writes into this test's ``tmp_path``, never into ``/tmp``."""
    _WORKDIR[:] = [tmp_path / "source"]


def _provider(**kwargs: object) -> DesktopScreenProvider:
    """A launch over a *complete* installation: constancia, evidence and chart on disk."""
    root = build_installation(_WORKDIR[0].parent)
    provider = build_screen_provider(
        workdir=_WORKDIR[0],
        data_root=root,
        selected_client=DEMO_RFC,
        **kwargs,  # type: ignore[arg-type]
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_profiles(provider.profiles, root)
    return provider


def _settle(provider: DesktopScreenProvider, *, limit: float = 20.0) -> None:
    """Wait for the background operation; fail rather than hang if it never finishes."""
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the process operation never finished")
        time.sleep(0.005)


class _FakeProcess:
    """A stand-in orchestrator: records the call, can be held open, answers or raises."""

    def __init__(self, *, run: PipelineRun | None = None, fault: BaseException | None = None):
        self.calls: list[dict[str, Any]] = []
        self._run = run
        self._fault = fault
        self.hold = False
        self.release = threading.Event()

    def run(self, artifacts: object = None, **kwargs: Any) -> PipelineRun:
        self.calls.append({"artifacts": artifacts, **kwargs})
        if self.hold:
            self.release.wait(10)
        if self._fault is not None:
            raise self._fault
        assert self._run is not None, "the fake needs a run to answer"
        return self._run


def _run(status: JobStatus = JobStatus.COMPLETED, **overrides: Any) -> PipelineRun:
    base: dict[str, Any] = {
        "run_id": RUN_ID,
        "flow": PipelineFlow.PROCESS,
        "client_rfc": Rfc(demo_assets.DEMO_RFC),
        "status": status,
        "started_at": datetime(2026, 11, 1, tzinfo=UTC),
        "period": "2026-11",
        "per_stage": (
            StageReport(stage="onboarding"),
            StageReport(stage="ingestion", counts=(("packages", 1), ("artifacts", 2))),
            StageReport(
                stage="fiscal",
                counts=(("parsed", 1), ("quarantined", 1), ("failed", 0), ("conflicted", 0)),
            ),
            StageReport(
                stage="accounting",
                counts=(
                    ("posted", 0),
                    ("proposed", 1),
                    ("skipped", 0),
                    ("refused", 0),
                    ("postings", 1),
                ),
            ),
        ),
        "finished_at": datetime(2026, 11, 1, 0, 1, tzinfo=UTC),
    }
    base.update(overrides)
    return PipelineRun(**base)


# --- the view: assets, not profiles, decide availability --------------------


def test_the_process_screen_is_available_before_any_profile_exists() -> None:
    """Onboarding happens *inside* the run, so the first operation must be offered."""
    view = _provider().query(ScreenName.PROCESS)

    assert isinstance(view, ProcessView)
    assert view.available is True
    assert view.detail is None
    assert view.periods == (PERIOD,), "the months this installation holds evidence for"


def test_missing_evidence_disables_the_operation_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A taxpayer with no evidence answers honestly instead of running on nothing."""
    monkeypatch.setattr(
        "sat_descarga_masiva.composition.providers.desktop._extracted_artifacts",
        lambda source: (),
    )
    provider = _provider()

    view = provider.query(ScreenName.PROCESS)
    outcome = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)

    assert view.available is False
    assert view.detail == "no_evidence"
    assert outcome.accepted is False
    assert outcome.detail == "no_evidence"
    assert outcome.result is None
    assert provider.progress.snapshot().running is False


def test_process_unavailable_is_retired() -> None:
    """The refusal this step replaces must not survive anywhere in the provider."""
    source = inspect.getsource(inspect.getmodule(DesktopScreenProvider))

    assert "process_unavailable" not in source


# --- dispatch: exactly one use case call, with the committed evidence ------


def test_a_run_dispatches_the_orchestrator_once_with_the_demo_evidence() -> None:
    process = _FakeProcess(run=_run())
    provider = _provider(process=process)

    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    _settle(provider)

    assert started.accepted is True
    assert len(process.calls) == 1
    call = process.calls[0]
    # The artifacts are this taxpayer's own, handed in rather than re-downloaded: §6's raw
    # store already holds the package, and the extraction the download performed is what the
    # fiscal stage reads.
    artifacts = call["artifacts"]
    assert isinstance(artifacts, tuple) and len(artifacts) == 2
    assert {artifact.tipo for artifact in artifacts} == {"ingreso"}
    assert call.get("package") is None
    assert call.get("manifest") is None
    assert call["csf"] == demo_assets.constancia_bytes()
    # No FIEL is read in a scripted installation: §7a's third leg is the configured taxpayer.
    assert call["client_rfc"] == Rfc(demo_assets.DEMO_RFC)
    assert (call["period"], call["run_id"]) == ("2026-11", RUN_ID)


def test_the_report_copies_the_runs_status_failed_stage_and_counts() -> None:
    """Every field is the run's own: nothing here is estimated or renamed."""
    returned = _run(JobStatus.FAILED, failed_stage="fiscal")
    provider = _provider(process=_FakeProcess(run=returned))

    provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.operation == ScreenName.PROCESS.value
    assert report.accepted is True  # the request was accepted; the *run* failed
    assert report.status == "failed"
    assert report.failed_stage == "fiscal"
    assert report.detail == "fiscal"
    assert [(stage.stage, dict(stage.counts)) for stage in report.stages] == [
        (stage.stage, dict(stage.counts)) for stage in returned.per_stage
    ]
    assert report.documents == 1  # the fiscal stage's own `parsed` counter


def test_a_defect_is_reported_as_a_failure_and_releases_the_slot() -> None:
    """The provider owns the slot, so a raised defect must still finish the operation."""
    provider = _provider(process=_FakeProcess(fault=MappingNotConfigured("no chart")))

    provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.accepted is False
    assert report.detail == "operation_failed"
    assert report.status is None  # no run was returned, so no run is claimed
    assert provider.progress.snapshot().running is False


def test_the_provider_does_not_classify_application_exceptions() -> None:
    """One generic answer: classifying a stage's fault is the orchestrator's job, not a screen's."""
    source = inspect.getsource(DesktopScreenProvider._run_process)

    for application_error in (
        "SatClientError",
        "UnbalancedJournalCommit",
        "MappingNotConfigured",
        "CsfParseError",
        "ExtractionError",
        "failed_stage",
    ):
        assert application_error not in source

    assert source.count("except Exception") == 1


# --- the shared slot: one operation at a time, whichever screen asked ------


def test_a_second_run_is_refused_while_one_is_in_flight() -> None:
    process = _FakeProcess(run=_run())
    process.hold = True
    provider = _provider(process=process)

    first = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
    try:
        assert first.accepted is True
        assert process.release.wait(0) is False

        second = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=PERIOD)
        assert second.accepted is False
        assert second.detail == "operation_running"
        assert len(process.calls) == 1
        # one slot for every screen: a running process disables download too
        assert provider.query(ScreenName.DOWNLOAD).available is False
    finally:
        process.release.set()
    _settle(provider)

    assert len(process.calls) == 1
    assert provider.progress.report is not None


def test_a_period_outside_the_offered_range_is_refused_before_the_slot_is_claimed() -> None:
    process = _FakeProcess(run=_run())
    provider = _provider(process=process)

    with pytest.raises(ScreenRequestError, match="not offered"):
        provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=Period(2020, 1))

    assert process.calls == []
    assert provider.progress.snapshot().running is False


def test_the_progress_channel_still_only_reports() -> None:
    """The channel a page polls stays read-only: a snapshot and the last report."""
    provider = _provider()

    assert isinstance(provider.progress, ProgressChannel)
