"""M1-H (R3): 5011 ends the run as QUOTA_WAIT — no in-process wait for a reset.

Polling that happened *before* SAT answered 5011 is legitimate; what must never
happen is sleeping afterwards, guessing a reset hour, or reporting the range as
empty/NOT_FOUND (§7).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sat_descarga_masiva.application.policies.backoff import ExponentialBackoff, PollingPolicy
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
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import Package, SubmitResult, VerificationResult
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc

RID = "4e80345d-917f-40bb-a98f-4a73939353c5"


class Clock:
    def now(self) -> datetime:
        return datetime(2026, 1, 1)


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


class SequenceSat:
    """Replies are popped in verify-call order; every submission is one request."""

    def __init__(self, *verifications: VerificationResult) -> None:
        self._queue = list(verifications)
        self.submissions = 0
        self.verify_calls = 0
        self.downloaded: list[PackageId] = []

    def authenticate(self, identity: object) -> AccessToken:
        now = datetime(2026, 1, 1)
        return AccessToken("t", now, now + timedelta(minutes=5))

    def request(self, query: object, token: object) -> SubmitResult:
        self.submissions += 1
        return SubmitResult(RequestId(RID), SatStatusCode("5000"), "ok")

    def verify(self, request_id: RequestId, rfc: object, token: object) -> VerificationResult:
        self.verify_calls += 1
        return self._queue.pop(0)

    def download(self, package_id: PackageId, rfc: object, token: object) -> Package:
        self.downloaded.append(package_id)
        return Package(package_id, b"PK")


def build_uc(sat: SequenceSat, sleeper: Sleeper) -> ExecuteDownloadUseCase:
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
        sleeper=sleeper,
        progress=NullProgressReporter(),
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


QUOTA = VerificationResult(RequestState.ACCEPTED, SatStatusCode("5011"))
PROCESSING = VerificationResult(RequestState.PROCESSING, SatStatusCode("5000"))


def test_quota_exhaustion_is_a_quota_wait_outcome() -> None:
    sat = SequenceSat(QUOTA)
    outcome = build_uc(sat, Sleeper()).execute(_query())

    assert outcome.classification is ErrorClassification.QUOTA_WAIT
    assert outcome.packages == ()
    assert outcome.batches == ()
    assert sat.downloaded == []


def test_quota_exhaustion_is_not_an_empty_success() -> None:
    sat = SequenceSat(QUOTA)
    outcome = build_uc(sat, Sleeper()).execute(_query())

    assert outcome.classification is not ErrorClassification.OK
    assert outcome.classification is not ErrorClassification.NOT_FOUND


def test_no_wait_is_added_after_the_quota_answer() -> None:
    """One poll waited for PROCESSING; the 5011 answer must add nothing."""
    sleeper = Sleeper()
    sat = SequenceSat(PROCESSING, QUOTA)
    outcome = build_uc(sat, sleeper).execute(_query())

    assert sat.verify_calls == 2  # quota is terminal: it is not re-polled
    assert sleeper.sleeps == [timedelta(seconds=1)]  # only the pre-quota poll
    assert outcome.classification is ErrorClassification.QUOTA_WAIT


def test_quota_exhaustion_issues_a_single_request() -> None:
    sat = SequenceSat(QUOTA)
    build_uc(sat, Sleeper()).execute(_query())
    assert sat.submissions == 1
