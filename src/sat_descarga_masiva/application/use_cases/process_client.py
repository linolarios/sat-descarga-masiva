"""ExecuteProcessUseCase — the Process flow's run for one client and period (§7).

    validate the period -> record the attempt RUNNING -> onboarding -> profile gate
                        -> ingestion -> fiscal stage -> accounting -> export -> DIOT
                        -> map the stages' reports onto the run's status

Decisions, each traceable:

- **One owner of the whole operation, not two.** §7 gives the `fiscal` stage its own report
  (M2.8) and `PipelineRun` the run-level facts — `flow`, `client_rfc`, `period`, `status`,
  `failed_stage`, `per_stage`. This use case supplies exactly those and owns the *sequence*:
  onboarding, the current-attempt gate, the profile-presence gate, ingestion, the fiscal stage
  and accounting. The desktop provider dispatches this one call and reads the returned run; it
  never sequences a stage, aggregates a count or interprets an exception.
- **The attempt is recorded before it happens.** §7: "a stage (infrastructure)
  failure prevents later stages for that client" — so the RUNNING row is saved first, and a
  failure still leaves a row naming the stage that failed.
- **The current onboarding attempt decides; a stored profile is never sufficient.** The
  profile the onboarding stage returns *is* the authorisation, so `outcome.onboarded` is checked
  before and independently of `profiles.latest(...)`: a profile left by an earlier run cannot
  re-authorise a contributor whose constancia no longer matches.
- **§7's own status rule, no new vocabulary.** §7 says `FAILED` = "nothing parsed
  ⇒ client error" and that `PARTIAL` proceeds with a quarantine count, so the run is `COMPLETED`
  once the stage parsed at least one document and `FAILED` when it parsed none (all-quarantined
  and empty sets included — D7).
- **The period is validated metadata.** Validated up front (before any row is written) and
  stored verbatim; it selects nothing (D2/D3).
- **Two failure rules, one observation point.** An *expected* operational failure — a
  `SatClientError`, which is the closed set every stage adapter translates its own library faults
  into — is persisted as `FAILED` at that stage and **returned**. A *defect* (anything else,
  including `UnbalancedJournalCommit`, which is a writer bug) is persisted as `FAILED` at that
  stage and then **re-raised unchanged**. Both hold because every stage call goes through
  `_stage_call`, the only place in this module that observes an exception, and because the
  persistence it performs there is a synchronous `PipelineRunRepository.save`.

"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol, TypeVar

from sat_descarga_masiva.application.ports.persistence import (
    ContributorProfileRepository,
    PipelineRunRepository,
)
from sat_descarga_masiva.application.ports.services import Clock
from sat_descarga_masiva.application.ports.transactions import UnitOfWork
from sat_descarga_masiva.application.use_cases.process_documents import (
    STAGE as FISCAL_STAGE,
)
from sat_descarga_masiva.application.use_cases.process_documents import (
    ProcessDocumentsUseCase,
)
from sat_descarga_masiva.application.use_cases.resolve_status import STATUS_STAGE, StatusResult
from sat_descarga_masiva.contabilidad.journal import PostingState
from sat_descarga_masiva.domain.errors import SatClientError, UnbalancedJournalCommit
from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.manifest import Manifest
from sat_descarga_masiva.domain.model.pipeline_run import PipelineFlow, PipelineRun, StageReport
from sat_descarga_masiva.domain.model.results import Package
from sat_descarga_masiva.domain.model.source import ExtractedXml, sha256_hex
from sat_descarga_masiva.domain.model.value_objects import Period, Rfc
from sat_descarga_masiva.fiscal.projection import ProcessedDocument

if TYPE_CHECKING:
    # Annotation-only: the application layer keeps one result type per use case, and importing
    # the siblings at runtime would make this module depend on the stages it orchestrates.
    from sat_descarga_masiva.application.use_cases.execute_accounting import AccountingResult
    from sat_descarga_masiva.application.use_cases.export_period import ExportResult
    from sat_descarga_masiva.application.use_cases.generate_diot import DiotResult

STAGE_ONBOARDING = "onboarding"
"""§7a's onboarding step: the profile the process flow runs *with*, not a §7 stage."""

INGESTION_STAGE = "ingestion"
"""The package -> extracted-artifact step (§6), when the caller supplies a package."""

ACCOUNTING_STAGE = "accounting"
"""The per-document accounting step (§8), when it is wired."""

EXPORT_STAGE = "export"
"""§11 M4's workbook for the period, when the export is wired."""

DIOT_STAGE = "diot"
"""§9's monthly DIOT draft, when the generator is wired."""

PARSED_COUNT = "parsed"
"""The `fiscal` stage's counter for "became a current fiscal projection" (§7's rule)."""

PROFILE_MISSING_MESSAGE = "profile_missing"
"""No persisted profile for this taxpayer: ``[C]`` must onboard it, Process never does.

The code is stable and the sentence is the page's. It is reported at
``STAGE_ONBOARDING`` (the existing stage name History already renders as ``REGISTRO``)
because that is the step that could not be satisfied — but the step now only *reads*.
"""

CSF_PROFILE_MISMATCH_MESSAGE = "csf_profile_mismatch"
"""The constancia on disk is not the one the stored profile was built from.

Configuration retained it and created the profile atomically enough that this cannot
happen by itself; it means somebody replaced (or deleted and re-copied) the PDF after
onboarding. Reporting it separately from ``profile_missing`` is what stops a stale
profile from authorising a contributor whose constancia no longer matches.
"""

_T = TypeVar("_T")


class IngestionStage(Protocol):
    """The package-ingestion capability (§6), as the orchestrator uses it."""

    def ingest(self, package: Package, manifest: Manifest) -> tuple[ExtractedXml, ...]: ...


class AccountingStage(Protocol):
    """The accounting capability (§8), one document at a time."""

    def execute(
        self, processed: ProcessedDocument, *, contributor_rfc: Rfc
    ) -> AccountingResult: ...


class StatusStage(Protocol):
    """§6a's status-observation capability: runs once over the period's projected documents."""

    def execute(
        self, documents: Sequence[ProcessedDocument], *, contributor_rfc: Rfc
    ) -> StatusResult: ...


class ExportStage(Protocol):
    """§11 M4's export capability, as the orchestrator uses it."""

    def execute(self, *, client_rfc: Rfc, period: str) -> ExportResult: ...


class DiotStage(Protocol):
    """§9's DIOT capability, as the orchestrator uses it."""

    def execute(self, *, client_rfc: Rfc, period: str) -> DiotResult: ...


class _CloseRun(Exception):
    """Internal control flow: an expected failure already closed and persisted the run."""

    def __init__(self, run: PipelineRun) -> None:
        super().__init__(run.run_id)
        self.run = run


class ExecuteProcessUseCase:
    """Run §7's Process flow for one client and period."""

    def __init__(  # noqa: PLR0913 (each collaborator is a distinct, optional capability)
        self,
        *,
        profiles: ContributorProfileRepository,
        runs: PipelineRunRepository,
        stage: ProcessDocumentsUseCase,
        clock: Clock,
        ingestion: IngestionStage | None = None,
        accounting: AccountingStage | None = None,
        export: ExportStage | None = None,
        diot: DiotStage | None = None,
        transactions: UnitOfWork | None = None,
        status: StatusStage | None = None,
    ) -> None:
        self._profiles = profiles
        self._runs = runs
        self._stage = stage
        self._clock = clock
        self._ingestion = ingestion
        self._status = status
        self._accounting = accounting
        self._export = export
        self._diot = diot
        self._transactions = transactions

    def run(  # noqa: PLR0913 (the run's own inputs: artifacts or package/manifest, plus identity)
        self,
        artifacts: tuple[ExtractedXml, ...] | None = None,
        *,
        client_rfc: Rfc,
        period: str,
        run_id: str,
        csf: bytes | None = None,
        package: Package | None = None,
        manifest: Manifest | None = None,
    ) -> PipelineRun:
        """Execute the flow and return the run row as it was persisted.

        ``csf`` is the constancia **on disk**, supplied only so the profile gate can prove
        the stored profile still describes it. This use case never parses it, never retains
        it and never writes a profile: onboarding belongs to ``[C]``.
        """
        validated_period = Period(period).value
        self._validate(artifacts, csf=csf, package=package, manifest=manifest)
        running = PipelineRun(
            run_id=run_id,
            flow=PipelineFlow.PROCESS,
            client_rfc=client_rfc,
            status=JobStatus.RUNNING,
            started_at=self._clock.now(),
            period=validated_period,
        )
        self._runs.save(running)
        try:
            return self._execute(
                running,
                client_rfc=client_rfc,
                run_id=run_id,
                period=validated_period,
                artifacts=artifacts,
                csf=csf,
                package=package,
                manifest=manifest,
            )
        except _CloseRun as closed:
            return closed.run

    def _validate(
        self,
        artifacts: tuple[ExtractedXml, ...] | None,
        *,
        csf: bytes | None,
        package: Package | None,
        manifest: Manifest | None,
    ) -> None:
        """Reject an unusable input combination *before* the attempt row is written."""
        if (package is None) != (manifest is None):
            raise ValueError("package and manifest are supplied together")
        if package is not None:
            if artifacts is not None:
                raise ValueError("supply artifacts or package/manifest, never both")
            if self._ingestion is None:
                raise ValueError("ingestion is not wired: cannot ingest a package")
        elif artifacts is None:
            raise ValueError("supply artifacts or package/manifest")

    def _execute(  # noqa: PLR0913 (the run's own inputs, passed through once)
        self,
        running: PipelineRun,
        *,
        client_rfc: Rfc,
        run_id: str,
        period: str,
        artifacts: tuple[ExtractedXml, ...] | None,
        csf: bytes | None,
        package: Package | None,
        manifest: Manifest | None,
    ) -> PipelineRun:
        """The linear stage sequence; every stage call goes through `_stage_call`."""
        reports: list[StageReport] = []

        # The profile gate. It *reads*; it never creates. Onboarding is `[C]`'s job (§2), so
        # a run that finds no profile stops here with a code that sends the accountant to
        # configuration instead of quietly minting one from a CSV it happened to find.
        resolved = self._stage_call(
            running, STAGE_ONBOARDING, lambda: self._profiles.latest(client_rfc)
        )
        if resolved is None or resolved.profile.rfc != client_rfc:
            return self._close(
                running,
                (StageReport(stage=STAGE_ONBOARDING, message=PROFILE_MISSING_MESSAGE),),
                failed_stage=STAGE_ONBOARDING,
            )
        if csf is not None and resolved.csf_hash != sha256_hex(csf):
            # A stored profile whose source is not the constancia on disk would authorise a
            # contributor the installation can no longer prove it onboarded.
            return self._close(
                running,
                (StageReport(stage=STAGE_ONBOARDING, message=CSF_PROFILE_MISMATCH_MESSAGE),),
                failed_stage=STAGE_ONBOARDING,
            )
        # No report on success: this is a *gate*, not a §7 stage, and a stage list that names
        # a step nothing was done in would be a report of work that did not happen.

        if package is not None and manifest is not None:
            ingestion = self._ingestion
            if ingestion is None:  # pragma: no cover - rejected by _validate
                raise ValueError("ingestion is not wired: cannot ingest a package")
            artifacts = self._stage_call(
                running, INGESTION_STAGE, lambda: ingestion.ingest(package, manifest)
            )
            reports.append(
                StageReport(
                    stage=INGESTION_STAGE,
                    counts=(("packages", 1), ("artifacts", len(artifacts))),
                )
            )

        if artifacts is None:  # pragma: no cover - rejected by _validate
            raise ValueError("supply artifacts or package/manifest")

        return self._run_stages(
            running,
            client_rfc=client_rfc,
            run_id=run_id,
            period=period,
            artifacts=artifacts,
            reports=reports,
        )

    def _run_stages(  # noqa: PLR0913 (the fiscal and accounting half of the sequence)
        self,
        running: PipelineRun,
        *,
        client_rfc: Rfc,
        run_id: str,
        period: str,
        artifacts: tuple[ExtractedXml, ...],
        reports: list[StageReport],
    ) -> PipelineRun:
        """The fiscal stage, accounting over what it projected, then the period's reports.

        The fiscal stage is a **prerequisite**, not a peer: §7 says a stage failure prevents
        later stages, and accounting, the workbook and the DIOT all read what the fiscal stage
        established. When it parses nothing there are no period facts to account or report, so
        the run closes FAILED here — before accounting, before `export`, before `diot` — and no
        downstream stage runs at all. Letting them run was how a failed run could still rewrite
        the period's workbook from an earlier run's ledger and look like a successful one.

        The period travels to the stage because it is the month the run *books* (§7): the stage
        uses it to keep documents from other months out of this month's facts.
        """
        collected: list[ProcessedDocument] = []
        if self._accounting is None:
            report = self._stage_call(
                running,
                FISCAL_STAGE,
                lambda: self._stage.process(
                    artifacts, contributor_rfc=client_rfc, run_id=run_id, period=period
                ),
            )
        else:
            report = self._stage_call(
                running,
                FISCAL_STAGE,
                lambda: self._stage.process(
                    artifacts,
                    contributor_rfc=client_rfc,
                    run_id=run_id,
                    on_projected=collected.append,
                    period=period,
                ),
            )
        reports.append(report)

        failed = _failure(report)
        if failed is not None:
            # Nothing parsed: the period's facts were never established. Close the run at the
            # stage that failed and do not touch the ledger, the workbook or the DIOT.
            return self._close(running, tuple(reports), failed_stage=failed)

        status = self._status
        if self._accounting is not None and status is not None:
            # Outside the accounting unit of work on purpose: the SAT calls can take minutes and
            # each answer is appended on its own, so a slow consulta never holds the ledger's
            # transaction open. A run cancelled here keeps the snapshots already written.
            observed = self._stage_call(
                running,
                STATUS_STAGE,
                lambda: status.execute(collected, contributor_rfc=client_rfc),
                prior=tuple(reports),
            )
            reports.append(_status_report(observed))

        if self._accounting is not None:
            results = self._stage_call(
                running,
                ACCOUNTING_STAGE,
                lambda: self._account(collected, client_rfc),
                prior=tuple(reports),
            )
            reports.append(_accounting_report(results))

        export = self._export
        if export is not None:
            exported = self._stage_call(
                running,
                EXPORT_STAGE,
                lambda: export.execute(client_rfc=client_rfc, period=period),
                prior=tuple(reports),
            )
            reports.append(_export_report(exported))

        diot = self._diot
        if diot is not None:
            drafted = self._stage_call(
                running,
                DIOT_STAGE,
                lambda: diot.execute(client_rfc=client_rfc, period=period),
                prior=tuple(reports),
            )
            reports.append(_diot_report(drafted))

        return self._close(running, tuple(reports), failed_stage=None)

    def _account(
        self, collected: list[ProcessedDocument], client_rfc: Rfc
    ) -> tuple[AccountingResult, ...]:
        """Account each collected document, inside the orchestrator-owned unit when wired."""
        accounting = self._accounting
        if accounting is None:  # pragma: no cover - only reached when accounting is wired
            return ()
        if self._transactions is None:
            return tuple(
                accounting.execute(document, contributor_rfc=client_rfc) for document in collected
            )
        with self._transactions.transaction():
            return tuple(
                accounting.execute(document, contributor_rfc=client_rfc) for document in collected
            )

    def _stage_call(
        self,
        running: PipelineRun,
        stage: str,
        call: Callable[[], _T],
        *,
        prior: tuple[StageReport, ...] = (),
    ) -> _T:
        """THE stage boundary: the only place in this module that observes an exception.

        Expected (`SatClientError`) => the run is persisted as FAILED at this stage and returned.
        `UnbalancedJournalCommit` and every other defect => persisted the same way, then re-raised
        unchanged, so a writer bug or a programming error is never dressed up as an outcome.

        ``prior`` is the reports of the stages that already finished: a failure closes the run
        with them *and* the failing stage, so a run that exported a workbook and then failed at
        the DIOT still records that the export happened. Dropping them would leave a written file
        on disk that the run's own record denies.
        """
        try:
            return call()
        except UnbalancedJournalCommit as exc:  # a writer bug, inside the hierarchy
            self._record_failure(running, stage, exc, prior=prior)
            raise
        except SatClientError as exc:  # expected operational failure: persisted and returned
            raise _CloseRun(
                self._close(
                    running,
                    (*prior, StageReport(stage=stage, message=str(exc))),
                    failed_stage=stage,
                )
            ) from exc
        except Exception as exc:  # every defect: persisted, then re-raised unchanged
            self._record_failure(running, stage, exc, prior=prior)
            raise

    def _record_failure(
        self,
        running: PipelineRun,
        stage: str,
        exc: BaseException,
        *,
        prior: tuple[StageReport, ...] = (),
    ) -> None:
        """Persist the FAILED run at `stage`; never mask `exc` (the caller re-raises it)."""
        try:
            self._close(
                running,
                (*prior, StageReport(stage=stage, message=str(exc))),
                failed_stage=stage,
            )
        except Exception as persist_exc:  # the original exception must still be the one seen
            exc.add_note(
                f"recording run {running.run_id!r} as FAILED at {stage!r} also failed: "
                f"{persist_exc!r}"
            )

    def _close(
        self, running: PipelineRun, reports: tuple[StageReport, ...], *, failed_stage: str | None
    ) -> PipelineRun:
        """Persist the run's outcome (§7: status, `failed_stage`, `per_stage`)."""
        finished = replace(
            running,
            status=JobStatus.FAILED if failed_stage is not None else JobStatus.COMPLETED,
            failed_stage=failed_stage,
            per_stage=reports,
            finished_at=self._clock.now(),
        )
        self._runs.save(finished)
        return finished


def _status_report(result: StatusResult) -> StageReport:
    """The status stage's counters: how many were asked and what the SAT said."""
    return StageReport(
        stage=STATUS_STAGE,
        counts=(
            ("checked", result.checked),
            ("vigente", result.vigente),
            ("cancelled", result.cancelled),
            ("unknown", result.unknown),
            ("unanswered", result.unanswered),
            ("fresh", result.fresh),
        ),
    )


def _accounting_report(results: tuple[AccountingResult, ...]) -> StageReport:
    """The accounting stage's own counters; `postings` is `proposed + posted`, computed once.

    An entry-less refusal (`decision.entry is None`) is a document no entry could be keyed for:
    it is counted `refused` and deliberately *not* a posting, because counting it would claim an
    entry the ledger never received.
    """
    posted = sum(1 for result in results if result.decision.posting_state is PostingState.POSTED)
    proposed = sum(
        1
        for result in results
        if result.decision.posting_state is PostingState.PROPOSED
        and result.decision.entry is not None
    )
    skipped = sum(1 for result in results if result.decision.posting_state is PostingState.SKIPPED)
    refused = sum(
        1
        for result in results
        if result.decision.entry is None
        and result.decision.posting_state is not PostingState.SKIPPED
    )
    return StageReport(
        stage=ACCOUNTING_STAGE,
        counts=(
            ("posted", posted),
            ("proposed", proposed),
            ("skipped", skipped),
            ("refused", refused),
            ("postings", proposed + posted),
        ),
    )


def _failure(report: StageReport) -> str | None:
    """§7's client error: the stage parsed nothing, so this run failed at that stage.

    The report speaks for its own stage, so the run does not have to know which
    stage ran — it only has to apply §7's rule to what the stage reported.
    """
    return None if dict(report.counts).get(PARSED_COUNT, 0) > 0 else report.stage


#: §11 M4 fixes the workbook at nine sheets, so the count is the milestone's own number rather
#: than a number this module chose.
EXPORTED_SHEETS = 9


def _export_report(result: ExportResult) -> StageReport:
    """The export stage's own counters: what it printed and whether a file landed."""
    workbook = result.report.workbook
    rows = sum(len(sheet.rows) for sheet in workbook.sheets)
    return StageReport(
        stage=EXPORT_STAGE,
        counts=(
            ("sheets", len(workbook.sheets)),
            ("rows", rows),
            ("findings", len(result.report.findings)),
            ("files", 1 if result.written else 0),
        ),
    )


def _diot_report(result: DiotResult) -> StageReport:
    """The DIOT stage's counters and its conclusion: rows drafted, refusals, files (§9).

    ``message`` carries the run's ``DiotOutcome`` value, because "no file" is four different
    answers — sin operaciones, not obligated, obligation undetermined, refused — and a stage that
    reported only ``files=0`` would leave a reader unable to tell them apart.
    """
    return StageReport(
        stage=DIOT_STAGE,
        message=result.outcome.value,
        counts=(
            ("rows", len(result.projection.rows)),
            ("refusals", len(result.refusals)),
            ("findings", len(result.findings)),
            ("files", 1 if result.emitted else 0),
        ),
    )
