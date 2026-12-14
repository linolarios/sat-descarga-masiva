"""M6-DESKTOP-UI: the Process orchestrator's sequence, gates and failure contract.

The provider dispatches one call; this module owns the order and the two failure rules.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from sat_descarga_masiva.application.use_cases import process_client as module
from sat_descarga_masiva.application.use_cases.process_client import (
    ACCOUNTING_STAGE,
    CSF_PROFILE_MISMATCH_MESSAGE,
    INGESTION_STAGE,
    PROFILE_MISSING_MESSAGE,
    STAGE_ONBOARDING,
    ExecuteProcessUseCase,
)
from sat_descarga_masiva.contabilidad.journal import PostingState
from sat_descarga_masiva.domain.errors import (
    CsfParseError,
    ExtractionError,
    MappingNotConfigured,
    UnbalancedJournalCommit,
)
from sat_descarga_masiva.domain.model.contributor import (
    ContributorProfile,
    ContributorProfileRecord,
    PersonaTipo,
    RegimenFiscal,
    SituacionFiscal,
)
from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.pipeline_run import PipelineRun, StageReport
from sat_descarga_masiva.domain.model.source import ExtractedXml, sha256_hex
from sat_descarga_masiva.domain.model.value_objects import Rfc

RFC = Rfc("WATM640917J45")
RUN_ID = "run-2026-01"
PERIOD = "2026-01"
T0 = datetime(2026, 1, 1, tzinfo=UTC)
T1 = datetime(2026, 1, 2, tzinfo=UTC)
FISCAL = "fiscal"
XML = ExtractedXml(uuid="123E4567-E89B-12D3-A456-426614174000", tipo="ingreso", sha256="a" * 64)
CSF = b"%PDF-1.4"
_PROFILE = ContributorProfileRecord(
    profile=ContributorProfile(
        rfc=RFC,
        nombre="WATSON SA",
        persona_tipo=PersonaTipo.MORAL,
        regimen_fiscal=RegimenFiscal(code="601", description="General"),
        situacion_fiscal=SituacionFiscal.ACTIVO,
    ),
    csf_hash=sha256_hex(CSF),
    csf_obtained_at=T0,
    profile_version=1,
    recorded_at=T0,
)
PACKAGE = SimpleNamespace(package_id="pkg-1", content=b"zip")
MANIFEST = SimpleNamespace()


def _report(**counts: int) -> StageReport:
    return StageReport(stage=FISCAL, counts=tuple(counts.items()))


def _parsed(count: int = 1) -> StageReport:
    return _report(parsed=count, quarantined=0, failed=0, conflicted=0)


class _Runs:
    def __init__(self, fail_on: int | None = None) -> None:
        self.saved: list[PipelineRun] = []
        self.fail_on = fail_on

    def save(self, run: PipelineRun) -> None:
        if self.fail_on is not None and len(self.saved) + 1 == self.fail_on:
            raise RuntimeError("run store offline")
        self.saved.append(run)

    def get(self, run_id: str) -> PipelineRun | None:
        # `save` is an upsert, so the row is the *last* state written for that run.
        return next((run for run in reversed(self.saved) if run.run_id == run_id), None)

    def for_client(self, client_rfc: Rfc) -> tuple[PipelineRun, ...]:
        return tuple(run for run in self.saved if run.client_rfc == client_rfc)


class _Profiles:
    def __init__(self, value: object | None = _PROFILE, fault: Exception | None = None) -> None:
        self.value = value
        self.saves = 0
        self.fault = fault
        self.reads: list[Rfc] = []
        self.events: list[str] = []

    def save(self, record: object) -> None:
        self.saves += 1

    def latest(self, client_rfc: Rfc) -> object | None:
        self.reads.append(client_rfc)
        self.events.append("latest")
        if self.fault is not None:
            raise self.fault
        return self.value


class _Clock:
    def __init__(self) -> None:
        self.calls = 0

    def now(self) -> datetime:
        self.calls += 1
        return T0 if self.calls == 1 else T1


class _Ingestion:
    def __init__(
        self, artifacts: tuple[ExtractedXml, ...] = (XML,), fault: Exception | None = None
    ) -> None:
        self.artifacts = artifacts
        self.fault = fault
        self.calls: list[object] = []

    def ingest(self, package: object, manifest: object) -> tuple[ExtractedXml, ...]:
        self.calls.append((package, manifest))
        if self.fault is not None:
            raise self.fault
        return self.artifacts


class _Fiscal:
    def __init__(
        self,
        report: StageReport | None = None,
        fault: Exception | None = None,
        projected: tuple[object, ...] = (),
    ) -> None:
        self.report = report if report is not None else _parsed()
        self.fault = fault
        self.projected = projected
        self.calls: list[tuple[ExtractedXml, ...]] = []

    def process(
        self,
        artifacts: tuple[ExtractedXml, ...],
        *,
        contributor_rfc: Rfc,
        run_id: str | None = None,
        on_projected: object = None,
        period: str | None = None,
    ) -> StageReport:
        self.calls.append(artifacts)
        if self.fault is not None:
            raise self.fault
        if callable(on_projected):
            for document in self.projected:
                on_projected(document)
        return self.report


class _Accounting:
    def __init__(self, results: tuple[object, ...] = (), fault: Exception | None = None) -> None:
        self.results = list(results)
        self.fault = fault
        self.calls: list[object] = []

    def execute(self, processed: object, *, contributor_rfc: Rfc) -> object:
        self.calls.append(processed)
        if self.fault is not None:
            raise self.fault
        return self.results[len(self.calls) - 1]


class _Harness:
    def __init__(self, **kwargs: object) -> None:
        self.runs = kwargs.pop("runs", None) or _Runs()
        self.profiles = kwargs.pop("profiles", None) or _Profiles()
        self.clock = _Clock()
        self.ingestion = kwargs.pop("ingestion", None) or _Ingestion()
        self.fiscal = kwargs.pop("fiscal", None) or _Fiscal()
        self.accounting = kwargs.pop("accounting", None)
        self.transactions = kwargs.pop("transactions", None)
        self.use_case = ExecuteProcessUseCase(
            profiles=self.profiles,
            runs=self.runs,
            stage=self.fiscal,
            clock=self.clock,
            ingestion=self.ingestion,
            accounting=self.accounting,
            transactions=self.transactions,
        )

    def run(self, artifacts: tuple[ExtractedXml, ...] | None = (XML,)) -> PipelineRun:
        return self.use_case.run(artifacts, client_rfc=RFC, period=PERIOD, run_id=RUN_ID)

    def run_package(self) -> PipelineRun:
        return self.use_case.run(
            client_rfc=RFC,
            period=PERIOD,
            run_id=RUN_ID,
            csf=b"%PDF-1.4",
            package=PACKAGE,
            manifest=MANIFEST,
        )


# --- the profile gate: Process reads, it never creates -------------------------------------


def test_process_never_creates_a_profile() -> None:
    """Onboarding belongs to ``[C]``: a Process run only *reads* the stored profile."""
    profiles = _Profiles()
    harness = _Harness(profiles=profiles)
    harness.run_package()
    assert profiles.saves == 0, "a run must never write a profile version"
    assert profiles.reads == [RFC], "it reads the profile exactly once, before the stages"


def test_the_profile_gate_reads_the_stored_profile_once() -> None:
    profiles = _Profiles()
    harness = _Harness(profiles=profiles)
    harness.run_package()
    assert profiles.events == ["latest"]


def test_a_profile_of_another_taxpayer_does_not_authorise_the_run() -> None:
    """A row keyed by the wrong RFC is not this contributor's authorisation."""
    other = ContributorProfileRecord(
        profile=ContributorProfile(
            rfc=Rfc("XAXX010101000"),
            nombre="OTRO",
            persona_tipo=PersonaTipo.MORAL,
            regimen_fiscal=RegimenFiscal(code="601", description="General"),
            situacion_fiscal=SituacionFiscal.ACTIVO,
        ),
        csf_hash=sha256_hex(CSF),
        csf_obtained_at=T0,
        profile_version=1,
        recorded_at=T0,
    )
    harness = _Harness(profiles=_Profiles(value=other))
    returned = harness.run_package()
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == STAGE_ONBOARDING
    assert returned.per_stage[0].message == PROFILE_MISSING_MESSAGE


def test_a_constancia_that_is_not_the_profiles_source_is_refused() -> None:
    """The stored profile names its CSF by hash; a different PDF on disk is not it."""
    harness = _Harness()
    returned = harness.use_case.run(
        client_rfc=RFC,
        period=PERIOD,
        run_id=RUN_ID,
        csf=b"%PDF-1.4 replaced later",
        package=PACKAGE,
        manifest=MANIFEST,
    )
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == STAGE_ONBOARDING
    assert returned.per_stage[0].message == CSF_PROFILE_MISMATCH_MESSAGE
    assert harness.ingestion.calls == []


def test_a_missing_profile_still_fails_the_compatibility_path() -> None:
    harness = _Harness(profiles=_Profiles(value=None))
    returned = harness.run((XML,))
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == STAGE_ONBOARDING
    assert returned.per_stage[0].message == PROFILE_MISSING_MESSAGE
    assert harness.fiscal.calls == []


def test_a_package_is_ingested_and_its_artifacts_reach_the_fiscal_stage() -> None:
    harness = _Harness()
    returned = harness.run_package()
    assert harness.ingestion.calls == [(PACKAGE, MANIFEST)]
    assert harness.fiscal.calls == [(XML,)]
    assert returned.status is JobStatus.COMPLETED
    assert [report.stage for report in returned.per_stage] == [INGESTION_STAGE, FISCAL]
    assert dict(returned.per_stage[0].counts) == {"packages": 1, "artifacts": 1}


# --- the two failure rules ----------------------------------------------------------------


def test_a_profile_store_failure_is_persisted_and_returned() -> None:
    harness = _Harness(profiles=_Profiles(fault=CsfParseError("constancia ilegible")))
    returned = harness.run_package()
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == STAGE_ONBOARDING
    assert "constancia ilegible" in (returned.per_stage[0].message or "")
    assert harness.ingestion.calls == []
    assert harness.fiscal.calls == []


def test_an_ingestion_failure_is_persisted_and_returned() -> None:
    harness = _Harness(ingestion=_Ingestion(fault=ExtractionError("zip inseguro")))
    returned = harness.run_package()
    assert returned.failed_stage == INGESTION_STAGE
    assert harness.fiscal.calls == []
    assert harness.runs.saved[-1] == returned


def test_a_fiscal_failure_is_persisted_and_returned() -> None:
    harness = _Harness(fiscal=_Fiscal(fault=ExtractionError("artifact alterado")))
    returned = harness.run()
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == FISCAL


def test_an_accounting_failure_is_persisted_and_returned() -> None:
    harness = _Harness(
        fiscal=_Fiscal(projected=(SimpleNamespace(name="doc"),)),
        accounting=_Accounting(fault=MappingNotConfigured("sin catalogo")),
    )
    returned = harness.run()
    assert returned.failed_stage == ACCOUNTING_STAGE
    # The fiscal stage *did* run and did report, so its report stays: a failure at a later
    # stage records what the earlier ones established instead of discarding it.
    assert [report.stage for report in returned.per_stage] == [FISCAL, ACCOUNTING_STAGE]


def test_a_writer_bug_is_persisted_and_then_raised() -> None:
    fault = UnbalancedJournalCommit("entry does not balance")
    harness = _Harness(
        fiscal=_Fiscal(projected=(SimpleNamespace(name="doc"),)),
        accounting=_Accounting(fault=fault),
    )
    with pytest.raises(UnbalancedJournalCommit) as caught:
        harness.run()
    assert caught.value is fault
    failed = harness.runs.saved[-1]
    assert failed.status is JobStatus.FAILED
    assert failed.failed_stage == ACCOUNTING_STAGE
    assert failed.finished_at == T1


def test_a_library_defect_is_persisted_and_then_raised() -> None:
    fault = RuntimeError("CFDIError: not a cfdi")
    harness = _Harness(fiscal=_Fiscal(fault=fault))
    with pytest.raises(RuntimeError) as caught:
        harness.run()
    assert caught.value is fault
    failed = harness.runs.saved[-1]
    assert failed.status is JobStatus.FAILED
    assert failed.failed_stage == FISCAL


def test_a_defect_in_the_profile_lookup_is_persisted_and_stops_the_flow() -> None:
    fault = RuntimeError("profile store is a defect")
    harness = _Harness(profiles=_Profiles(fault=fault))
    with pytest.raises(RuntimeError) as caught:
        harness.run_package()
    assert caught.value is fault
    failed = harness.runs.saved[-1]
    assert failed.status is JobStatus.FAILED
    assert failed.failed_stage == STAGE_ONBOARDING
    assert harness.ingestion.calls == []
    assert harness.fiscal.calls == []


def test_an_expected_failure_in_the_profile_lookup_is_returned() -> None:
    harness = _Harness(
        profiles=_Profiles(fault=ExtractionError("profile store unreadable")),
    )
    returned = harness.run_package()
    assert returned.status is JobStatus.FAILED
    assert returned.failed_stage == STAGE_ONBOARDING
    assert harness.ingestion.calls == []


def test_persistence_failure_does_not_mask_the_defect() -> None:
    fault = RuntimeError("CFDIError")
    harness = _Harness(runs=_Runs(fail_on=2), fiscal=_Fiscal(fault=fault))
    with pytest.raises(RuntimeError) as caught:
        harness.run()
    assert caught.value is fault
    assert any("FAILED" in note for note in getattr(fault, "__notes__", []))


# --- accounting counts and the unit of work ------------------------------------------------


def _decision(state: PostingState, entry: object | None) -> object:
    return SimpleNamespace(decision=SimpleNamespace(posting_state=state, entry=entry))


def test_the_accounting_report_counts_postings_as_proposed_plus_posted() -> None:
    documents = tuple(SimpleNamespace(name=f"doc-{index}") for index in range(4))
    harness = _Harness(
        fiscal=_Fiscal(projected=documents),
        accounting=_Accounting(
            results=(
                _decision(PostingState.POSTED, object()),
                _decision(PostingState.PROPOSED, object()),
                _decision(PostingState.SKIPPED, None),
                _decision(PostingState.PROPOSED, None),
            )
        ),
    )
    returned = harness.run()
    assert dict(returned.per_stage[-1].counts) == {
        "posted": 1,
        "proposed": 1,
        "skipped": 1,
        "refused": 1,
        "postings": 2,
    }


def test_the_accounting_stage_runs_inside_the_orchestrator_unit() -> None:
    entered: list[str] = []

    class _Unit:
        def __enter__(self) -> None:
            entered.append("enter")

        def __exit__(self, *exc: object) -> bool:
            entered.append("exit")
            return False

    class _Transactions:
        def transaction(self) -> _Unit:
            return _Unit()

    harness = _Harness(
        fiscal=_Fiscal(projected=(SimpleNamespace(name="doc"),)),
        accounting=_Accounting(results=(_decision(PostingState.PROPOSED, object()),)),
        transactions=_Transactions(),
    )
    harness.run()
    assert entered == ["enter", "exit"]


# --- the boundary is the only observation point --------------------------------------------


def test_every_collaborator_call_is_deferred_into_the_stage_boundary() -> None:
    source = Path(module.__file__ or "").read_text(encoding="utf-8")
    tree = ast.parse(source)
    lambdas = {id(node.body) for node in ast.walk(tree) if isinstance(node, ast.Lambda)}
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"latest", "ingest", "process"}
    ]
    assert calls  # the check is only meaningful against a real call graph
    assert all(id(call) in lambdas for call in calls)
    assert source.count("except Exception") == 2  # `_stage_call` and `_record_failure`
    assert "except BaseException" not in source
    assert "except:" not in source
