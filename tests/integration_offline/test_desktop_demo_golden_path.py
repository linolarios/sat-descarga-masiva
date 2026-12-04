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

import time
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
    Period,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.contabilidad.journal import PostingState
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from support.installation import build_installation

PERIOD = Period(2026, 11)


def _provider(workdir: Path) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=workdir, data_root=build_installation(workdir.parent / "datos")
    )
    assert isinstance(provider, DesktopScreenProvider)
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
    assert list(counts) == ["onboarding", "fiscal", "accounting", "export", "diot"]
    assert counts["onboarding"] == {}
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
