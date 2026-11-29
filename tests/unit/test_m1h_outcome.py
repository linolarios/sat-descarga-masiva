"""M1-H (R1): a DownloadOutcome states its terminal classification explicitly.

``packages == ()`` stops being a semantic discriminator: OK, NOT_FOUND,
PARTITION and QUOTA_WAIT stay distinguishable without inspecting package count,
and every package keeps the id of the SAT request that actually produced it
(§7).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from sat_descarga_masiva.application.policies.backoff import ImmediateBackoff, PollingPolicy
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
    def __init__(self) -> None:
        self.saved: list[RequestId] = []

    def save(self, request_id: RequestId) -> None:
        self.saved.append(request_id)

    def get(self, request_id: RequestId) -> RequestId | None:
        return None


class Identity:
    rfc = "AAA010101AAA"
    cer_base64 = "x"

    def sign(self, data: bytes) -> bytes:
        return b"sig"


class ScriptedSat:
    """One object satisfying all four SAT ports, scripted per request id."""

    def __init__(
        self, request_ids: list[str], verifications: dict[str, VerificationResult]
    ) -> None:
        self._request_ids = list(request_ids)
        self._verifications = verifications
        self.submitted: list[RequestId] = []
        self.verified: list[RequestId] = []
        self.downloaded: list[PackageId] = []

    def authenticate(self, identity: object) -> AccessToken:
        now = datetime(2026, 1, 1)
        return AccessToken("t", now, now + timedelta(minutes=5))

    def request(self, query: object, token: object) -> SubmitResult:
        request_id = RequestId(self._request_ids.pop(0))
        self.submitted.append(request_id)
        return SubmitResult(request_id, SatStatusCode("5000"), "ok")

    def verify(self, request_id: RequestId, rfc: object, token: object) -> VerificationResult:
        self.verified.append(request_id)
        return self._verifications[request_id.value]

    def download(self, package_id: PackageId, rfc: object, token: object) -> Package:
        self.downloaded.append(package_id)
        return Package(package_id, b"PK")


def build_uc(
    sat: ScriptedSat, *, sleeper: Sleeper | None = None, repo: Repo | None = None
) -> ExecuteDownloadUseCase:
    return ExecuteDownloadUseCase(
        identity=Identity(),
        auth=sat,
        requests_gw=sat,
        verifier=sat,
        downloader=sat,
        repository=repo if repo is not None else Repo(),
        clock=Clock(),
        backoff=ImmediateBackoff(),
        polling=PollingPolicy(timedelta(seconds=1), timedelta(seconds=1)),
        sleeper=sleeper if sleeper is not None else Sleeper(),
        progress=NullProgressReporter(),
    )


def _query(start: datetime | None = None, end: datetime | None = None) -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(start or datetime(2026, 1, 1), end or datetime(2026, 1, 31)),
        rfc_solicitante=Rfc("AAA010101AAA"),
        document_status=DocumentStatus.VIGENTE,
    )


def _one_day_query() -> DownloadQuery:
    """A single calendar day: the splittable floor (§7)."""
    return _query(datetime(2026, 1, 5), datetime(2026, 1, 5, 23, 59, 59))


def _vr(
    state: RequestState, code: str = "5000", packages: tuple[PackageId, ...] = ()
) -> VerificationResult:
    return VerificationResult(state, SatStatusCode(code), ids_paquetes=packages)


# --- R1: the terminal classification is explicit, never inferred from count ---


def test_a_completed_request_is_classified_ok() -> None:
    sat = ScriptedSat([RID], {RID: _vr(RequestState.COMPLETED, packages=(PackageId("P1"),))})
    outcome = build_uc(sat).execute(_query())
    assert outcome.classification is ErrorClassification.OK
    assert [pkg.package_id for pkg in outcome.packages] == [PackageId("P1")]


def test_an_empty_completed_request_is_still_ok() -> None:
    """COMPLETED with zero paquetes is a real, successful answer."""
    sat = ScriptedSat([RID], {RID: _vr(RequestState.COMPLETED)})
    outcome = build_uc(sat).execute(_query())
    assert outcome.classification is ErrorClassification.OK
    assert outcome.packages == ()


def test_nothing_found_is_classified_not_found() -> None:
    sat = ScriptedSat([RID], {RID: _vr(RequestState.COMPLETED, "5004")})
    outcome = build_uc(sat).execute(_query())
    assert outcome.classification is ErrorClassification.NOT_FOUND
    assert outcome.packages == ()


def test_daily_quota_is_classified_quota_wait() -> None:
    sat = ScriptedSat([RID], {RID: _vr(RequestState.ACCEPTED, "5011")})
    outcome = build_uc(sat).execute(_query())
    assert outcome.classification is ErrorClassification.QUOTA_WAIT
    assert outcome.packages == ()


def test_an_unsplittable_partition_request_stays_partition() -> None:
    """At the one-day floor a 5003 cannot be resolved and must stay non-clean."""
    sat = ScriptedSat([RID], {RID: _vr(RequestState.ACCEPTED, "5003")})
    outcome = build_uc(sat).execute(_one_day_query())
    assert outcome.classification is ErrorClassification.PARTITION
    assert outcome.packages == ()


@pytest.mark.parametrize("code", ["5003", "5004", "5011"])
def test_empty_package_lists_are_no_longer_interchangeable(code: str) -> None:
    """Three different meanings, three different classifications, same count."""
    sat = ScriptedSat([RID], {RID: _vr(RequestState.ACCEPTED, code)})
    outcome = build_uc(sat).execute(_one_day_query())
    assert outcome.packages == ()
    assert outcome.classification is not ErrorClassification.OK
    assert (
        outcome.classification
        is {
            "5003": ErrorClassification.PARTITION,
            "5004": ErrorClassification.NOT_FOUND,
            "5011": ErrorClassification.QUOTA_WAIT,
        }[code]
    )


# --- R1: packages carry the provenance of the request that produced them ---


def test_every_package_is_bound_to_the_request_that_produced_it() -> None:
    package_ids = (PackageId("P1"), PackageId("P2"))
    sat = ScriptedSat([RID], {RID: _vr(RequestState.COMPLETED, packages=package_ids)})
    outcome = build_uc(sat).execute(_query())

    assert len(outcome.batches) == 1
    batch = outcome.batches[0]
    assert batch.request_id == RequestId(RID)
    assert [pkg.package_id for pkg in batch.packages] == list(package_ids)


def test_a_non_clean_outcome_carries_no_batches() -> None:
    """Nothing to attribute means nothing to mis-attribute."""
    sat = ScriptedSat([RID], {RID: _vr(RequestState.COMPLETED, "5004")})
    outcome = build_uc(sat).execute(_query())
    assert outcome.batches == ()


def test_every_submitted_request_is_recorded_for_resumability() -> None:
    repo = Repo()
    sat = ScriptedSat([RID], {RID: _vr(RequestState.COMPLETED)})
    build_uc(sat, repo=repo).execute(_query())
    assert repo.saved == [RequestId(RID)]
