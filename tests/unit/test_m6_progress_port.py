"""M6-CLI-1: the application-level progress port is semantic, never graphical.

§7b splits honest progress into exactly two displays — an indeterminate wait
("work whose duration cannot be measured") and a determinate bar ("a real total
and real completed units") — and forbids a fabricated percentage. The port
therefore exposes only those two shapes: a named activity, or (completed, total).
A ratio without a real denominator cannot be expressed, so "never fabricate" is a
structural property rather than a code-review convention.

The port is presentation-free: no widget library, no terminal styling, no
decorative glyphs, no Spanish copy — §7b keeps all of that in the `cli/` adapter,
which picks the widget from the shape of the fact it received.

`NullProgressReporter` is §7b's sanctioned no-op (reporting genuinely disabled);
a recording double shows what a use case actually emitted, in order.
"""

from __future__ import annotations

import dataclasses
import inspect
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from sat_descarga_masiva.application.policies.backoff import ExponentialBackoff, PollingPolicy
from sat_descarga_masiva.application.ports import progress as progress_port
from sat_descarga_masiva.application.ports.progress import (
    Activity,
    ProgressReporter,
    UnitProgress,
)
from sat_descarga_masiva.application.progress import NullProgressReporter
from sat_descarga_masiva.application.use_cases.execute_download import ExecuteDownloadUseCase
from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification, SatStatusCode
from sat_descarga_masiva.domain.errors import SatRequestFailedError
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import (
    DownloadOutcome,
    Package,
    SubmitResult,
    VerificationResult,
)
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc

RID = "4e80345d-917f-40bb-a98f-4a73939353c5"
_AT = datetime(2026, 1, 1)


class RecordingProgressReporter:
    """The recording double of §7b: the calls a use case made, in order.

    Records only — no stream, no exception path — so it honours the
    passive-observer contract it stands in for.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def waiting(self, activity: Activity) -> None:
        self.calls.append(("waiting", activity.value))

    def units_completed(self, progress: UnitProgress) -> None:
        self.calls.append(("units_completed", str(progress.completed), str(progress.total)))

    @property
    def activities(self) -> list[str]:
        return [call[1] for call in self.calls if call[0] == "waiting"]

    @property
    def units(self) -> list[tuple[str, ...]]:
        return [call[1:] for call in self.calls if call[0] == "units_completed"]


# --- the port: two honest shapes, and nothing else --------------------------


def test_the_null_reporter_accepts_and_drops_every_signal() -> None:
    reporter = NullProgressReporter()
    assert reporter.waiting(Activity.POLLING) is None
    assert reporter.units_completed(UnitProgress(1, 2)) is None
    assert set(vars(reporter)) == set()


def _drive(reporter: ProgressReporter) -> None:
    """A typed consumer, so a renamed verb breaks this test at import time."""
    reporter.waiting(Activity.CHECKING_CREDENTIALS)
    reporter.units_completed(UnitProgress(completed=2, total=2))


def test_both_implementations_are_reporters_at_runtime() -> None:
    # mypy only covers `src`, so conformance of the out-of-tree implementations
    # is asserted at runtime rather than assumed.
    assert isinstance(NullProgressReporter(), ProgressReporter)
    assert isinstance(RecordingProgressReporter(), ProgressReporter)


def test_the_recording_double_satisfies_the_port_in_order() -> None:
    reporter = RecordingProgressReporter()
    _drive(reporter)
    assert reporter.calls == [
        ("waiting", "checking-credentials"),
        ("units_completed", "2", "2"),
    ]


def test_the_activity_vocabulary_is_the_closed_phase_set() -> None:
    """The phases a run may report, in the order events define them.

    The first three are §7b's unmeasurable SAT waits. ``downloading-packages`` and
    ``ingesting`` were added for the desktop's month/direction loop: both are real
    phases of a run, reported when the engine enters them — never a timer.
    """
    assert [activity.value for activity in Activity] == [
        "checking-credentials",
        "submitting-request",
        "polling",
        "downloading-packages",
        "ingesting",
    ]


def test_no_activity_describes_a_quota_reset_wait() -> None:
    # §7: once 5011 is known there is nothing in flight to animate — the range is
    # pending, so a "wait for the reset" activity must not exist at all.
    values = " ".join(activity.value for activity in Activity)
    for forbidden in ("quota", "reset", "tomorrow", "resume"):
        assert forbidden not in values


@pytest.mark.parametrize(("completed", "total"), [(-1, 2), (0, 0), (3, 2)])
def test_unit_progress_refuses_an_impossible_ratio(completed: int, total: int) -> None:
    with pytest.raises(ValueError, match="progress"):
        UnitProgress(completed=completed, total=total)


def test_unit_progress_is_a_frozen_value() -> None:
    progress = UnitProgress(0, 3)
    with pytest.raises(dataclasses.FrozenInstanceError):
        progress.completed = 1  # type: ignore[misc]


def test_the_port_exposes_no_way_to_express_a_percentage() -> None:
    public = {name for name in dir(ProgressReporter) if not name.startswith("_")}
    assert public == {"waiting", "units_completed"}
    assert [f.name for f in dataclasses.fields(UnitProgress)] == ["completed", "total"]
    # Both numbers travel together, so a ratio cannot be invented from one of them.
    parameters = inspect.signature(ProgressReporter.units_completed).parameters
    assert list(parameters) == ["self", "progress"]


def test_the_port_carries_no_presentation_vocabulary() -> None:
    source = Path(progress_port.__file__ or "").read_text(encoding="utf-8").lower()
    for token in ("rich", "color", "colour", "emoji", "ansi", "tqdm", "spinner", "print("):
        assert token not in source, token
    assert sorted(progress_port.__all__) == ["Activity", "ProgressReporter", "UnitProgress"]


# --- wiring: what the Download use case actually reports ---------------------


class ScriptedSat:
    """Implements all four SAT ports; replies are popped in verify-call order."""

    def __init__(self, *replies: VerificationResult) -> None:
        self._replies = list(replies)
        self.authentications = 0
        self.submissions = 0
        self.verified = 0
        self.downloaded: list[PackageId] = []

    def authenticate(self, identity: object) -> AccessToken:
        self.authentications += 1
        return AccessToken("token", _AT, _AT + timedelta(minutes=5))

    def request(self, query: object, token: object) -> SubmitResult:
        self.submissions += 1
        return SubmitResult(RequestId(RID), SatStatusCode("5000"), "ok")

    def verify(self, request_id: RequestId, rfc: object, token: object) -> VerificationResult:
        self.verified += 1
        return self._replies.pop(0)

    def download(self, package_id: PackageId, rfc: object, token: object) -> Package:
        self.downloaded.append(package_id)
        return Package(package_id, b"PK")


class Clock:
    def now(self) -> datetime:
        return _AT


class Sleeper:
    def __init__(self) -> None:
        self.sleeps: list[timedelta] = []

    def sleep(self, duration: timedelta) -> None:
        self.sleeps.append(duration)


class Repo:
    def save(self, request_id: RequestId) -> None: ...

    def get(self, request_id: RequestId) -> RequestId | None:
        return None


class Identity:
    rfc = "AAA010101AAA"
    cer_base64 = "x"

    def sign(self, data: bytes) -> bytes:
        return b"sig"


def _reply(
    state: RequestState, code: str = "5000", packages: tuple[str, ...] = ()
) -> VerificationResult:
    ids = tuple(map(PackageId, packages))
    return VerificationResult(state, SatStatusCode(code), ids_paquetes=ids)


def build_uc(sat: ScriptedSat, reporter: ProgressReporter) -> ExecuteDownloadUseCase:
    policy = PollingPolicy(
        initial_delay=timedelta(seconds=1),
        max_delay=timedelta(seconds=4),
        timeout=timedelta(hours=1),
    )
    return ExecuteDownloadUseCase(
        identity=Identity(),
        auth=sat,
        requests_gw=sat,
        verifier=sat,
        downloader=sat,
        repository=Repo(),
        clock=Clock(),
        backoff=ExponentialBackoff(policy),
        polling=policy,
        sleeper=Sleeper(),
        progress=reporter,
    )


def _query() -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, 1, 1), datetime(2026, 1, 31)),
        rfc_solicitante=Rfc("AAA010101AAA"),
        document_status=DocumentStatus.VIGENTE,
    )


def _one_day_query() -> DownloadQuery:
    """A single calendar day: the splittable floor of §7."""
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, 1, 5), datetime(2026, 1, 5, 23, 59, 59)),
        rfc_solicitante=Rfc("AAA010101AAA"),
        document_status=DocumentStatus.VIGENTE,
    )


def test_a_completed_run_reports_credential_submit_poll_and_download_activity() -> None:
    sat = ScriptedSat(_reply(RequestState.COMPLETED, packages=("P1",)))
    reporter = RecordingProgressReporter()

    build_uc(sat, reporter).execute(_query())

    assert reporter.activities == [
        "checking-credentials",
        "submitting-request",
        "polling",
        "downloading-packages",
    ]


def test_packages_report_real_completed_units_of_a_real_total() -> None:
    sat = ScriptedSat(_reply(RequestState.COMPLETED, packages=("P1", "P2")))
    reporter = RecordingProgressReporter()

    build_uc(sat, reporter).execute(_query())

    assert reporter.units == [("0", "2"), ("1", "2"), ("2", "2")]
    assert sat.downloaded == [PackageId("P1"), PackageId("P2")]


def test_nothing_found_reports_no_units() -> None:
    sat = ScriptedSat(_reply(RequestState.COMPLETED, "5004"))
    reporter = RecordingProgressReporter()

    outcome = build_uc(sat, reporter).execute(_query())

    assert outcome.classification is ErrorClassification.NOT_FOUND
    assert reporter.units == []


def test_a_successful_run_without_packages_reports_no_units() -> None:
    sat = ScriptedSat(_reply(RequestState.COMPLETED))
    reporter = RecordingProgressReporter()

    outcome = build_uc(sat, reporter).execute(_query())

    assert outcome.classification is ErrorClassification.OK
    assert reporter.units == []


def test_a_quota_wait_reports_no_units_and_no_extra_activity() -> None:
    sat = ScriptedSat(_reply(RequestState.ACCEPTED, "5011"))
    reporter = RecordingProgressReporter()

    outcome = build_uc(sat, reporter).execute(_query())

    assert outcome.classification is ErrorClassification.QUOTA_WAIT
    # Nothing is animated after the answer: exactly the activity that happened.
    assert reporter.activities == [
        "checking-credentials",
        "submitting-request",
        "polling",
    ]
    assert reporter.units == []


def test_a_partition_at_the_one_day_floor_reports_no_units() -> None:
    sat = ScriptedSat(_reply(RequestState.ACCEPTED, "5003"))
    reporter = RecordingProgressReporter()

    outcome = build_uc(sat, reporter).execute(_one_day_query())

    assert outcome.classification is ErrorClassification.PARTITION
    assert reporter.units == []


def test_a_duplicate_reports_no_units_and_still_raises() -> None:
    sat = ScriptedSat(_reply(RequestState.ACCEPTED, "5005"))
    reporter = RecordingProgressReporter()

    with pytest.raises(SatRequestFailedError):
        build_uc(sat, reporter).execute(_query())

    assert reporter.units == []
    assert sat.downloaded == []


def test_each_partitioned_child_reports_its_own_real_total() -> None:
    sat = ScriptedSat(
        _reply(RequestState.ACCEPTED, "5003"),
        _reply(RequestState.COMPLETED, packages=("P1",)),
        _reply(RequestState.COMPLETED, packages=("P2", "P3")),
    )
    reporter = RecordingProgressReporter()

    outcome = build_uc(sat, reporter).execute(_query())

    assert outcome.classification is ErrorClassification.OK
    # Each child reports units against its own real total — never a fabricated
    # aggregate across ranges whose totals were unknown when the run started.
    assert reporter.units == [("0", "1"), ("1", "1"), ("0", "2"), ("1", "2"), ("2", "2")]
    # One credential check and one submission per SAT request (§7: per request).
    assert reporter.activities.count("checking-credentials") == 3
    assert reporter.activities.count("submitting-request") == 3


# --- the contract itself: reporting is a passive observer -------------------


def test_reporting_cannot_change_the_outcome() -> None:
    """§7b: an implementation observes, it never influences the run.

    Same scenario, two implementations: the recorded outcome must be identical, so
    no reporting call can leak into amounts, ordering or classification.
    """

    def run(reporter: ProgressReporter) -> DownloadOutcome:
        sat = ScriptedSat(_reply(RequestState.COMPLETED, packages=("P1", "P2")))
        return build_uc(sat, reporter).execute(_query())

    silent = run(NullProgressReporter())
    recorded = run(RecordingProgressReporter())

    assert recorded == silent
    assert [package.package_id for package in recorded.packages] == [
        PackageId("P1"),
        PackageId("P2"),
    ]


def test_the_port_documents_the_non_throwing_obligation() -> None:
    # The obligation is contractual: the engine keeps no defensive handler, so the
    # contract has to say so where an implementer will read it.
    source = Path(progress_port.__file__ or "").read_text(encoding="utf-8")
    assert "passive observer" in source
    assert source.count("Must not raise.") == 2
    # Semantic non-interference, not zero runtime cost: an adapter may add
    # observational overhead, it may not change what the run decides or records.
    assert "control-flow semantics" in source
    assert "observational overhead" in source
