"""M2-T W3: ExecuteProcessUseCase — the Process flow's run, stage and status (§7).

One invocation of §7's Process flow for one client:

    validate the period -> record the attempt RUNNING -> run the fiscal stage
                        -> map the stage's counts onto the run's status

Decisions, each traceable:

- **A run is an execution of a flow, not a second copy of the stage.** §7 keeps
  `fiscal` as its own stage with its own report (M2.8); this use case adds the run-level facts §7
  asks for — `flow`, `client_rfc`, `period`, `status`, `failed_stage`, `per_stage` — and
  delegates every document decision untouched.
- **The attempt is recorded before it happens.** The RUNNING row is written first,
  so a stage failure still leaves a run row that says which stage failed (§7: "a stage
  (infrastructure) failure prevents later stages for that client").
- **§7's own status rule.** `FAILED` is "nothing parsed ⇒ client error" and
  `PARTIAL` proceeds: so a run is `COMPLETED` as soon as the stage parsed at least one document,
  and `FAILED` when it parsed none — including the all-quarantined and empty-set cases (D7). No
  new status vocabulary is minted: `JobStatus` already is RUNNING/COMPLETED/FAILED.
- **The process flow requires a resolved profile.** §7/process-flow-resolved-profile — "requires
  a resolved
  `ContributorProfile`"; with none stored, the run fails its pre-condition before any fiscal work
  and no stage runs. That is §7's "per-client error": it is reported on this client's run row,
  not raised as a batch-aborting fault.
- **A stage fault is recorded and then propagates.** §7 wants `failed_stage`
  persisted; M2.8's rule is that a store-integrity failure must never be swallowed. Both hold:
  the row is saved as FAILED at that stage and the exception continues to the caller.
- **`period` is orchestration metadata.** §7/§9 use `YYYY-MM`, so it is validated
  as that shape and stored verbatim; it selects nothing — the artifact set is the caller's, and
  no filtering, discovery or dedup happens here (D2/D3).

"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sat_descarga_masiva.application.use_cases import process_client as process_client_module
from sat_descarga_masiva.application.use_cases.generate_diot import DiotOutcome
from sat_descarga_masiva.application.use_cases.process_client import ExecuteProcessUseCase
from sat_descarga_masiva.application.use_cases.resolve_status import StatusResult
from sat_descarga_masiva.contabilidad.journal import PostingState
from sat_descarga_masiva.domain.errors import ExtractionError, OperationCancelledError
from sat_descarga_masiva.domain.model.contributor import (
    ContributorProfile,
    ContributorProfileRecord,
    PersonaTipo,
    RegimenFiscal,
    SituacionFiscal,
)
from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.pipeline_run import PipelineFlow, PipelineRun, StageReport
from sat_descarga_masiva.domain.model.source import ExtractedXml
from sat_descarga_masiva.domain.model.value_objects import Period, Rfc

RFC = Rfc("WATM640917J45")
RUN_ID = "run-2026-01"
PERIOD = "2026-01"
T0 = datetime(2026, 1, 1, tzinfo=UTC)
T1 = datetime(2026, 1, 2, tzinfo=UTC)
FISCAL = "fiscal"
ONBOARDING = "onboarding"
XML_A = ExtractedXml(uuid="123E4567-E89B-12D3-A456-426614174000", tipo="ingreso", sha256="a" * 64)
XML_B = ExtractedXml(uuid="4E80345D-917F-40BB-A98F-4A73939353C5", tipo="egreso", sha256="b" * 64)


def _report(**counts: int) -> StageReport:
    return StageReport(
        stage=FISCAL, message=None, counts=tuple((name, count) for name, count in counts.items())
    )


def _parsed(count: int = 1) -> StageReport:
    return _report(parsed=count, quarantined=0, failed=0, conflicted=0)


def _profile_record() -> ContributorProfileRecord:
    return ContributorProfileRecord(
        profile=ContributorProfile(
            rfc=RFC,
            nombre="PERSONA FISICA DE PRUEBA",
            persona_tipo=PersonaTipo.FISICA,
            regimen_fiscal=RegimenFiscal("612", "Personas fisicas con actividades empresariales"),
            situacion_fiscal=SituacionFiscal.ACTIVO,
        ),
        csf_hash="c" * 64,
        csf_obtained_at=T0,
        profile_version=1,
        recorded_at=T0,
    )


@dataclass
class _Clock:
    instants: list[datetime]
    calls: int = 0

    def now(self) -> datetime:
        instant = self.instants[self.calls]
        self.calls += 1
        return instant


class _Runs:
    """`PipelineRunRepository`: an upsert of the run's operational fields."""

    def __init__(self) -> None:
        self.saved: list[PipelineRun] = []
        self.rows: dict[str, PipelineRun] = {}

    def save(self, run: PipelineRun) -> None:
        self.saved.append(run)
        self.rows[run.run_id] = run

    def get(self, run_id: str) -> PipelineRun | None:
        return self.rows.get(run_id)

    def for_client(self, client_rfc: Rfc) -> tuple[PipelineRun, ...]:
        return tuple(run for run in self.rows.values() if run.client_rfc == client_rfc)


class _Profiles:
    """Only the read the pre-condition needs: `latest`."""

    def __init__(self, latest: ContributorProfileRecord | None = None) -> None:
        self._latest = latest
        self.reads: list[Rfc] = []

    def latest(self, client_rfc: Rfc) -> ContributorProfileRecord | None:
        self.reads.append(client_rfc)
        return self._latest


@dataclass
class _Stage:
    """Stands in for M2.8's `ProcessDocumentsUseCase`."""

    report: StageReport
    events: list[str]
    fault: Exception | None = None
    calls: list[tuple[tuple[ExtractedXml, ...], Rfc, str | None, str | None]] = field(
        default_factory=list
    )

    def process(
        self,
        artifacts: tuple[ExtractedXml, ...],
        *,
        contributor_rfc: Rfc,
        run_id: str | None = None,
        on_projected: Callable[[object], None] | None = None,
        period: str | None = None,
    ) -> StageReport:
        self.calls.append((artifacts, contributor_rfc, run_id, period))
        self.events.append("fiscal_stage")
        if on_projected is not None and self.report.counts:
            on_projected(object())
        if self.fault is not None:
            raise self.fault
        return self.report


@dataclass
class _Accounting:
    """Stands in for §8's accounting stage: it records and answers one POSTED result."""

    events: list[str]
    fault: Exception | None = None

    def execute(self, processed: object, *, contributor_rfc: Rfc) -> object:
        self.events.append("accounting")
        if self.fault is not None:
            raise self.fault
        return _AccountingResult()


@dataclass
class _Status:
    """Stands in for §6a's status stage: it records what the fiscal stage handed it."""

    events: list[str]
    fault: Exception | None = None
    received: list[object] = field(default_factory=list)

    def execute(self, documents: object, *, contributor_rfc: Rfc) -> object:
        self.events.append("status")
        self.received.extend(documents)  # type: ignore[call-overload]
        if self.fault is not None:
            raise self.fault
        return StatusResult(checked=1, vigente=1)


@dataclass(frozen=True)
class _AccountingResult:
    """The two facts the accounting report reads off a result."""

    @property
    def decision(self) -> object:
        return _Decision()


@dataclass(frozen=True)
class _Decision:
    posting_state: PostingState = PostingState.POSTED
    entry: object = "entry"


@dataclass
class _Export:
    """Stands in for §11 M4's workbook writer."""

    events: list[str]
    written: bool = True
    fault: Exception | None = None

    def execute(self, *, client_rfc: Rfc, period: str) -> object:
        self.events.append("export")
        if self.fault is not None:
            raise self.fault
        return _ExportResult(written=self.written)


@dataclass(frozen=True)
class _Workbook:
    sheets: tuple[object, ...] = ()


@dataclass(frozen=True)
class _ExportReport:
    """What §11 M4's report object carries: the workbook and its findings."""

    workbook: _Workbook = _Workbook()
    findings: tuple[object, ...] = ()


@dataclass(frozen=True)
class _ExportResult:
    written: bool
    report: object = _ExportReport()


@dataclass
class _Diot:
    """Stands in for §9's DIOT draft."""

    events: list[str]
    fault: Exception | None = None

    def execute(self, *, client_rfc: Rfc, period: str) -> object:
        self.events.append("diot")
        if self.fault is not None:
            raise self.fault
        return _DiotResult()


@dataclass(frozen=True)
class _Projection:
    rows: tuple[object, ...] = ()


@dataclass(frozen=True)
class _DiotResult:
    outcome: DiotOutcome = DiotOutcome.FILE_WRITTEN
    projection: object = _Projection()
    refusals: tuple[object, ...] = ()
    findings: tuple[object, ...] = ()

    @property
    def emitted(self) -> bool:
        return self.outcome is DiotOutcome.FILE_WRITTEN


@dataclass
class _Harness:
    """The use case plus every double it was wired to, with one shared event log."""

    use_case: ExecuteProcessUseCase
    runs: _Runs
    profiles: _Profiles
    stage: _Stage
    clock: _Clock
    events: list[str]
    status: _Status | None = None

    def run(self, artifacts: tuple[ExtractedXml, ...] = (XML_A,)) -> PipelineRun:
        return self.use_case.run(artifacts, client_rfc=RFC, period=PERIOD, run_id=RUN_ID)


def _harness(
    *,
    report: StageReport | None = None,
    onboarded: bool = True,
    stage_fault: Exception | None = None,
    with_reports: bool = False,
    export_fault: Exception | None = None,
    diot_fault: Exception | None = None,
    with_status: bool = False,
    status_fault: Exception | None = None,
) -> _Harness:
    events: list[str] = []
    runs = _Runs()
    profiles = _Profiles(latest=_profile_record() if onboarded else None)
    clock = _Clock(instants=[T0, T1, T1, T1])
    stage = _Stage(
        report=report if report is not None else _parsed(), events=events, fault=stage_fault
    )
    accounting = _Accounting(events=events) if with_reports else None
    export = _Export(events=events, fault=export_fault) if with_reports else None
    diot = _Diot(events=events, fault=diot_fault) if with_reports else None
    status = _Status(events=events, fault=status_fault) if with_status else None
    return _Harness(
        use_case=ExecuteProcessUseCase(
            profiles=profiles,
            runs=runs,
            stage=stage,
            clock=clock,
            accounting=accounting,  # type: ignore[arg-type]
            export=export,  # type: ignore[arg-type]
            diot=diot,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
        ),
        runs=runs,
        profiles=profiles,
        stage=stage,
        clock=clock,
        events=events,
        status=status,
    )


def test_the_attempt_is_recorded_running_before_the_stage_runs() -> None:
    harness = _harness()
    returned = harness.run()
    running = harness.runs.saved[0]
    assert running.status is JobStatus.RUNNING
    assert running.flow is PipelineFlow.PROCESS
    assert running.client_rfc == RFC
    assert running.period == PERIOD
    assert running.run_id == RUN_ID
    assert running.started_at == T0
    assert (running.finished_at, running.failed_stage) == (None, None)
    assert returned.status is JobStatus.COMPLETED


def test_the_stage_receives_the_artifacts_and_the_client_identity() -> None:
    """D2/D3: the caller's artifact set goes to the stage as-is — nothing is selected."""
    harness = _harness()
    harness.run((XML_A, XML_B))
    assert harness.stage.calls == [((XML_A, XML_B), RFC, RUN_ID, PERIOD)]


def test_a_run_that_parsed_documents_completes() -> None:
    harness = _harness(report=_parsed(2))
    returned = harness.run()
    assert returned.status is JobStatus.COMPLETED
    assert returned.failed_stage is None
    assert returned.per_stage == (_parsed(2),)
    assert returned.finished_at == T1
    assert harness.runs.get(RUN_ID) == returned
    assert [run.status for run in harness.runs.saved] == [JobStatus.RUNNING, JobStatus.COMPLETED]


def test_a_run_that_parsed_nothing_fails_at_the_fiscal_stage() -> None:
    """§7: FAILED = nothing parsed (client error), including all-quarantined (D7)."""
    report = _report(parsed=0, quarantined=3, failed=0, conflicted=0)
    harness = _harness(report=report)
    returned = harness.run()
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == FISCAL
    assert returned.per_stage == (report,)
    assert returned.finished_at == T1


# --- §7: a failed prerequisite cannot produce downstream outputs ------------


def test_the_stage_is_told_which_period_the_run_books() -> None:
    """The month the run is *for* is what the fiscal stage filters evidence by (§7)."""
    harness = _harness()
    harness.run()
    assert harness.stage.calls[0][3] == PERIOD


def test_a_successful_run_runs_the_stages_in_order() -> None:
    harness = _harness(with_reports=True)
    returned = harness.run()

    assert harness.events == ["fiscal_stage", "accounting", "export", "diot"]
    assert returned.status is JobStatus.COMPLETED
    assert [report.stage for report in returned.per_stage] == [
        "fiscal",
        "accounting",
        "export",
        "diot",
    ]


def test_a_failed_fiscal_stage_stops_before_every_downstream_stage() -> None:
    """§7: "a stage failure prevents later stages" — accounting included.

    Nothing parsed means the period's facts were not established, so a workbook or a DIOT
    built now would describe an earlier run's ledger while claiming to be this one's output.
    """
    report = _report(parsed=0, quarantined=0, failed=1, conflicted=0)
    harness = _harness(report=report, with_reports=True)
    returned = harness.run()

    assert harness.events == ["fiscal_stage"], "no accounting, no export, no DIOT"
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == FISCAL
    assert [stage.stage for stage in returned.per_stage] == ["fiscal"]


def test_a_run_that_fails_at_fiscal_reports_no_export_stage_at_all() -> None:
    """A stage that did not run is absent, not reported with zero files."""
    harness = _harness(
        report=_report(parsed=0, quarantined=0, failed=0, conflicted=0), with_reports=True
    )
    returned = harness.run()

    stages = [report.stage for report in returned.per_stage]
    assert "export" not in stages
    assert "diot" not in stages


def test_an_export_that_finished_is_kept_when_the_diot_stage_fails() -> None:
    """A later failure must not erase a report an earlier stage really produced."""
    harness = _harness(with_reports=True, diot_fault=RuntimeError("diot broke"))
    with pytest.raises(RuntimeError, match="diot broke"):
        harness.run()

    recorded = harness.runs.get(RUN_ID)
    assert recorded is not None
    assert recorded.status is JobStatus.FAILED
    assert recorded.failed_stage == "diot"
    stages = [report.stage for report in recorded.per_stage]
    assert stages == [
        "fiscal",
        "accounting",
        "export",
        "diot",
    ], "the export really ran, so it stays in the run's record"
    export = next(report for report in recorded.per_stage if report.stage == "export")
    assert dict(export.counts)["files"] == 1
    failed = recorded.per_stage[-1]
    assert failed.message is not None
    assert "diot broke" in failed.message


def test_a_fiscal_failure_never_calls_the_export_or_diot_stages() -> None:
    """The doubles themselves are the assertion: neither was asked to write anything."""
    harness = _harness(
        report=_report(parsed=0, quarantined=1, failed=0, conflicted=0), with_reports=True
    )
    harness.run()
    assert "export" not in harness.events
    assert "diot" not in harness.events
    assert "accounting" not in harness.events


def test_an_empty_artifact_set_fails_the_run_after_still_recording_the_attempt() -> None:
    """§7: "an empty/absent extracted set ⇒ per-client error" — the stage still runs."""
    harness = _harness(report=_report(parsed=0, quarantined=0, failed=0, conflicted=0))
    returned = harness.run(())
    assert harness.stage.calls == [((), RFC, RUN_ID, PERIOD)]
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == FISCAL
    assert [run.status for run in harness.runs.saved] == [JobStatus.RUNNING, JobStatus.FAILED]


def test_a_client_without_a_resolved_profile_fails_before_any_fiscal_work() -> None:
    """§7/process-flow-resolved-profile — the process flow "requires a resolved
    ContributorProfile"."""
    harness = _harness(onboarded=False)
    returned = harness.run()
    assert harness.profiles.reads == [RFC]
    assert harness.stage.calls == []  # no stage ran
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == ONBOARDING
    assert [report.stage for report in returned.per_stage] == [ONBOARDING]
    assert [run.status for run in harness.runs.saved] == [JobStatus.RUNNING, JobStatus.FAILED]
    assert harness.runs.get(RUN_ID) == returned


def test_an_expected_stage_failure_is_recorded_and_returned() -> None:
    """A `SatClientError` is the closed set of operational faults: persisted, then returned.

    M2.8's "never swallow a store-integrity failure" still holds — the failure is on the run row,
    as `failed_stage`, rather than thrown away — but the caller observes it as an outcome, because
    a client whose artifact is unreadable is not a defect in this program.
    """
    harness = _harness(stage_fault=ExtractionError("extracted artifact 1 hash mismatch"))
    returned = harness.run()
    failed = harness.runs.saved[-1]
    assert returned == failed
    assert failed.status is JobStatus.FAILED
    assert failed.failed_stage == FISCAL
    assert failed.finished_at == T1
    assert harness.runs.get(RUN_ID) == failed
    assert [report.stage for report in failed.per_stage] == [FISCAL]
    assert "hash mismatch" in (failed.per_stage[0].message or "")


def test_a_malformed_period_is_rejected_before_any_row_is_written() -> None:
    """D3: the period is orchestration `YYYY-MM` metadata — validated, never guessed."""
    for period in ("2026-13", "2026-1", "2026-00", "enero", "", "2026-01-01"):
        harness = _harness()
        with pytest.raises(ValueError, match="period"):
            harness.use_case.run((XML_A,), client_rfc=RFC, period=period, run_id=RUN_ID)
        assert harness.runs.saved == []
        assert harness.stage.calls == []
        assert harness.clock.calls == 0


def test_the_period_value_object_accepts_only_iso_year_month() -> None:
    assert Period("2026-01").value == "2026-01"
    assert Period("2026-12").value == "2026-12"
    with pytest.raises(ValueError, match="period"):
        Period("2026-13")


def test_the_run_is_closed_with_the_next_clock_reading() -> None:
    harness = _harness()
    harness.run()
    assert harness.clock.calls == 2
    assert [run.started_at for run in harness.runs.saved] == [T0, T0]
    assert harness.runs.saved[-1].finished_at == T1


def test_the_status_stage_runs_between_parse_and_accounting_over_what_parse_projected() -> None:
    """§6a: the seam is real only if status sees the fiscal stage's output and precedes accounting.

    A status stage that ran after accounting (or never) would leave every document UNKNOWN when
    accounting joins snapshots, so nothing could post. The order is asserted from one shared event
    log, and the stage must have received the very documents the fiscal stage projected.
    """
    harness = _harness(with_reports=True, with_status=True)

    run = harness.run()

    assert harness.events == ["fiscal_stage", "status", "accounting", "export", "diot"]
    assert harness.status is not None
    assert len(harness.status.received) == 1  # the one document the fiscal stage projected
    assert [report.stage for report in run.per_stage] == [
        FISCAL,
        "status",
        "accounting",
        "export",
        "diot",
    ]
    status_report = dict(run.per_stage[1].counts)
    assert status_report["checked"] == 1
    assert status_report["vigente"] == 1
    assert run.status is JobStatus.COMPLETED


def test_the_status_stage_is_skipped_when_it_is_not_wired() -> None:
    harness = _harness(with_reports=True)

    run = harness.run()

    assert "status" not in harness.events
    assert "status" not in [report.stage for report in run.per_stage]


def test_the_status_stage_does_not_run_when_nothing_parsed() -> None:
    harness = _harness(report=_parsed(0), with_reports=True, with_status=True)

    run = harness.run()

    assert harness.events == ["fiscal_stage"]
    assert run.failed_stage == FISCAL


def test_closing_during_the_status_stage_ends_the_run_and_never_reaches_accounting() -> None:
    """Cooperative cancellation: the stage's wait raised, so the run closes FAILED *at status*.

    Accounting, the workbook and the DIOT must not run over documents whose status was only
    partly observed; the snapshots already written stay (asserted in the stage's own test).
    """
    harness = _harness(
        with_reports=True, with_status=True, status_fault=OperationCancelledError("closing")
    )

    run = harness.run()

    assert harness.events == ["fiscal_stage", "status"]
    assert run.status is JobStatus.FAILED
    assert run.failed_stage == "status"
    assert [report.stage for report in run.per_stage] == [FISCAL, "status"]


def test_the_use_case_takes_only_its_own_collaborators() -> None:
    """No fiscal-event writer and no document repository: those belong to M2.8 (§4, D8).

    The optional capabilities are exactly the stages this orchestrator owns the sequence of —
    ingestion, accounting (§8) and, since M4/M5, the period's two reports
    (§11 M4's workbook and §9's DIOT draft) and, since §6a, the status resolution that
    sits between parse and accounting; nothing else may be handed in.
    """
    parameters = inspect.signature(ExecuteProcessUseCase.__init__).parameters
    collaborators = sorted(name for name in parameters if name != "self")
    assert collaborators == [
        "accounting",
        "clock",
        "diot",
        "export",
        "ingestion",
        "profiles",
        "runs",
        "stage",
        "status",
        "transactions",
    ]


def test_the_process_client_module_imports_nothing_from_infrastructure_or_libraries() -> None:
    """Purity check: the run row is written through ports, never through an adapter."""
    source = Path(process_client_module.__file__ or "").read_text(encoding="utf-8")
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    modules += [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]
    assert modules  # the check is only meaningful against a real import list
    assert not [
        module
        for module in modules
        if module.startswith(("sat_descarga_masiva.infrastructure", "sqlite3", "lxml", "satcfdi"))
    ]


# --- acceptance: a partial fiscal failure blocks everything downstream -------


def test_a_stage_fault_mid_batch_never_reaches_accounting_export_or_diot() -> None:
    """A document-level fault is not a document *outcome*: the run closes at `fiscal`.

    ``ExtractionError`` means our own copy of an artifact is untrustworthy (§6a.2) — not that
    this CFDI is bad — so it is an expected operational failure: persisted, returned, never
    swallowed. Nothing downstream may run on the strength of a batch that did not finish being
    read; a workbook built now would describe an incomplete set.
    """
    harness = _harness(stage_fault=ExtractionError("artifact changed"), with_reports=True)

    returned = harness.run((XML_A, XML_B))

    assert harness.events == ["fiscal_stage"], "no accounting, no export, no DIOT"
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == FISCAL
    assert [report.stage for report in returned.per_stage] == [FISCAL]
    assert "artifact changed" in (returned.per_stage[0].message or "")


def test_a_writer_bug_mid_batch_also_stops_before_every_downstream_stage() -> None:
    """The defect path: persisted as FAILED at `fiscal`, then re-raised unchanged."""
    harness = _harness(stage_fault=RuntimeError("bug en la etapa"), with_reports=True)

    with pytest.raises(RuntimeError, match="bug en la etapa"):
        harness.run((XML_A, XML_B))

    assert harness.events == ["fiscal_stage"]
    recorded = harness.runs.get(RUN_ID)
    assert recorded is not None
    assert recorded.status is JobStatus.FAILED
    assert recorded.failed_stage == FISCAL
    assert [report.stage for report in recorded.per_stage] == [FISCAL]


def test_a_partial_fiscal_result_still_reaches_the_periods_reports() -> None:
    """§7's PARTIAL is not a failure: one document parsed, two quarantined, reports produced.

    The boundary this pins: *failed* means nothing was established (`parsed == 0`, a fault, or
    an empty month), and only that blocks downstream. A batch with real postings runs to the
    end, and the quarantined documents are named in the report a human reads.
    """
    report = _report(parsed=1, quarantined=2, failed=0, conflicted=0)
    harness = _harness(report=report, with_reports=True)
    returned = harness.run()

    assert harness.events == ["fiscal_stage", "accounting", "export", "diot"]
    assert returned.status is JobStatus.COMPLETED
    assert [stage.stage for stage in returned.per_stage] == [
        FISCAL,
        "accounting",
        "export",
        "diot",
    ]
