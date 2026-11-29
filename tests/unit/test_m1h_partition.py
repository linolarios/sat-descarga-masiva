"""M1-H (R2): a 5003 partitions the logical range, and never loses the result.

SAT transport resolution is one second and both bounds are inclusive, so a
lossless split uses ``23:59:59`` as the last second of the left child and
``00:00:00`` as the first of the right (§7).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sat_descarga_masiva.application.policies.backoff import ImmediateBackoff, PollingPolicy
from sat_descarga_masiva.application.policies.download import split_date_range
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
from sat_descarga_masiva.domain.model.manifest import Manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import Package, SubmitResult, VerificationResult
from sat_descarga_masiva.domain.model.source import ExtractedXml
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc
from sat_descarga_masiva.facade.client import SatDownloadClient, VersionInfo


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


class SeqSat:
    """Scripted SAT: one fresh request id per submission, replies popped in order."""

    def __init__(self, *verifications: VerificationResult) -> None:
        self._queue = list(verifications)
        self._next = 0
        self.queries: list[DownloadQuery] = []
        self.submitted: list[RequestId] = []
        self.downloaded: list[PackageId] = []

    def authenticate(self, identity: object) -> AccessToken:
        now = datetime(2026, 1, 1)
        return AccessToken("t", now, now + timedelta(minutes=5))

    def request(self, query: DownloadQuery, token: object) -> SubmitResult:
        self.queries.append(query)
        request_id = RequestId(f"00000000-0000-4000-8000-{self._next:012d}")
        self._next += 1
        self.submitted.append(request_id)
        return SubmitResult(request_id, SatStatusCode("5000"), "ok")

    def verify(self, request_id: RequestId, rfc: object, token: object) -> VerificationResult:
        return self._queue.pop(0)

    def download(self, package_id: PackageId, rfc: object, token: object) -> Package:
        self.downloaded.append(package_id)
        return Package(package_id, b"PK")


class RecordingIngester:
    def __init__(self) -> None:
        self.calls: list[tuple[Package, Manifest]] = []

    def ingest(self, package: Package, manifest: Manifest) -> tuple[ExtractedXml, ...]:
        self.calls.append((package, manifest))
        return ()


def build_uc(sat: SeqSat) -> ExecuteDownloadUseCase:
    return ExecuteDownloadUseCase(
        identity=Identity(),
        auth=sat,
        requests_gw=sat,
        verifier=sat,
        downloader=sat,
        repository=Repo(),
        clock=Clock(),
        backoff=ImmediateBackoff(),
        polling=PollingPolicy(timedelta(seconds=1), timedelta(seconds=1)),
        sleeper=Sleeper(),
        progress=NullProgressReporter(),
    )


def _query(start: datetime, end: datetime) -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(start, end),
        rfc_solicitante=Rfc("AAA010101AAA"),
        document_status=DocumentStatus.VIGENTE,
    )


def _january() -> DownloadQuery:
    return _query(datetime(2026, 1, 1), datetime(2026, 1, 31))


def _vr(
    state: RequestState, code: str = "5000", packages: tuple[PackageId, ...] = ()
) -> VerificationResult:
    return VerificationResult(state, SatStatusCode(code), ids_paquetes=packages)


PARTITIONED = _vr(RequestState.ACCEPTED, "5003")
NOTHING = _vr(RequestState.COMPLETED, "5004")


def _ok(*packages: str) -> VerificationResult:
    return _vr(RequestState.COMPLETED, packages=tuple(PackageId(p) for p in packages))


# --- the splitter: pure, lossless, strictly shrinking ---


def _days(date_range: DateRange) -> int:
    return (date_range.end.date() - date_range.start.date()).days + 1


def test_a_single_calendar_day_cannot_be_split() -> None:
    one_day = DateRange(datetime(2026, 1, 5), datetime(2026, 1, 5, 23, 59, 59))
    assert split_date_range(one_day) is None


def test_the_children_cover_the_parent_exactly() -> None:
    parent = DateRange(datetime(2026, 1, 1), datetime(2026, 1, 31))
    halves = split_date_range(parent)
    assert halves is not None
    left, right = halves

    assert left.start == parent.start  # outer bounds are the parent's own
    assert right.end == parent.end
    assert left.end < right.start  # no shared instant, no gap at 1-second resolution
    assert right.start - left.end == timedelta(seconds=1)
    assert _days(left) + _days(right) == _days(parent)


def test_each_child_is_strictly_smaller_than_the_parent() -> None:
    for days in range(2, 64):
        parent = DateRange(datetime(2026, 1, 1), datetime(2026, 1, 1) + timedelta(days=days - 1))
        halves = split_date_range(parent)
        assert halves is not None
        left, right = halves
        assert _days(left) < days
        assert _days(right) < days


def test_a_two_day_range_splits_into_two_single_days() -> None:
    parent = DateRange(datetime(2026, 1, 1), datetime(2026, 1, 2, 23, 59, 59))
    halves = split_date_range(parent)
    assert halves is not None
    left, right = halves

    assert (left.start, left.end) == (
        datetime(2026, 1, 1),
        datetime(2026, 1, 1, 23, 59, 59),
    )
    assert (right.start, right.end) == (
        datetime(2026, 1, 2),
        datetime(2026, 1, 2, 23, 59, 59),
    )


def test_repeated_splitting_terminates_on_single_days() -> None:
    pending = [DateRange(datetime(2026, 3, 1), datetime(2026, 3, 31))]
    leaves = 0
    while pending:
        current = pending.pop()
        halves = split_date_range(current)
        if halves is None:
            leaves += 1
        else:
            pending.extend(halves)
    assert leaves == 31  # one leaf per calendar day, no duplicates, no gaps


def test_the_split_preserves_a_mid_day_start() -> None:
    parent = DateRange(datetime(2026, 1, 1, 12), datetime(2026, 1, 3, 6))
    halves = split_date_range(parent)
    assert halves is not None
    left, right = halves
    assert left.start == datetime(2026, 1, 1, 12)
    assert right.end == datetime(2026, 1, 3, 6)
    assert left.end == datetime(2026, 1, 2, 23, 59, 59)


# --- the use case: execute children, merge honestly ---


def test_a_two_day_range_issues_one_request_per_child() -> None:
    sat = SeqSat(PARTITIONED, NOTHING, NOTHING)
    outcome = build_uc(sat).execute(_query(datetime(2026, 1, 1), datetime(2026, 1, 2)))

    assert len(sat.submitted) == 3  # parent + two children
    assert outcome.classification is ErrorClassification.NOT_FOUND
    assert outcome.packages == ()


def test_the_children_are_smaller_and_cover_the_parent() -> None:
    sat = SeqSat(PARTITIONED, NOTHING, NOTHING)
    parent = _query(datetime(2026, 1, 1), datetime(2026, 1, 2))
    build_uc(sat).execute(parent)

    first, left, right = (query.date_range for query in sat.queries)
    assert (first.start, first.end) == (parent.date_range.start, parent.date_range.end)
    assert _days(left) == _days(right) == 1
    assert left.start == parent.date_range.start
    assert right.end == parent.date_range.end


def test_packages_from_both_children_are_downloaded_exactly_once() -> None:
    sat = SeqSat(PARTITIONED, _ok("A"), _ok("B"))
    outcome = build_uc(sat).execute(_query(datetime(2026, 1, 1), datetime(2026, 1, 2)))

    assert [pkg.package_id for pkg in outcome.packages] == [PackageId("A"), PackageId("B")]
    assert sat.downloaded == [PackageId("A"), PackageId("B")]
    assert outcome.classification is ErrorClassification.OK


def test_each_child_package_keeps_its_own_request_id() -> None:
    sat = SeqSat(PARTITIONED, _ok("A"), _ok("B"))
    outcome = build_uc(sat).execute(_query(datetime(2026, 1, 1), datetime(2026, 1, 2)))

    assert [batch.request_id for batch in outcome.batches] == sat.submitted[1:]
    assert [pkg.package_id for batch in outcome.batches for pkg in batch.packages] == [
        PackageId("A"),
        PackageId("B"),
    ]


def test_partition_is_not_retained_on_a_fully_resolved_parent() -> None:
    sat = SeqSat(PARTITIONED, _ok("A"), NOTHING)
    outcome = build_uc(sat).execute(_query(datetime(2026, 1, 1), datetime(2026, 1, 2)))
    assert outcome.classification is ErrorClassification.OK


def test_all_children_empty_means_the_parent_found_nothing() -> None:
    sat = SeqSat(PARTITIONED, NOTHING, NOTHING)
    outcome = build_uc(sat).execute(_query(datetime(2026, 1, 1), datetime(2026, 1, 2)))
    assert outcome.classification is ErrorClassification.NOT_FOUND


def test_a_partition_at_the_one_day_floor_stays_non_clean() -> None:
    sat = SeqSat(PARTITIONED)
    query = _query(datetime(2026, 1, 5), datetime(2026, 1, 5, 23, 59, 59))
    outcome = build_uc(sat).execute(query)

    assert len(sat.submitted) == 1  # nothing left to split
    assert outcome.classification is ErrorClassification.PARTITION
    assert outcome.packages == ()


def test_nested_partitioning_recurses_to_single_days() -> None:
    """4 days: parent 5003 -> 2+2 -> each 5003 -> 1-day leaves that resolve."""
    sat = SeqSat(
        PARTITIONED,
        PARTITIONED,
        NOTHING,
        NOTHING,
        PARTITIONED,
        NOTHING,
        NOTHING,
    )
    query = _query(datetime(2026, 1, 1), datetime(2026, 1, 4, 23, 59, 59))
    outcome = build_uc(sat).execute(query)

    assert len(sat.submitted) == 7
    assert [_days(q.date_range) for q in sat.queries] == [4, 2, 1, 1, 2, 1, 1]
    assert outcome.classification is ErrorClassification.NOT_FOUND


def test_a_non_clean_child_stops_the_run_and_discards_success() -> None:
    """Fail fast: the right sibling is never requested once the left is non-clean."""
    sat = SeqSat(PARTITIONED, _ok("A"), _vr(RequestState.ACCEPTED, "5011"))
    outcome = build_uc(sat).execute(_query(datetime(2026, 1, 1), datetime(2026, 1, 2)))

    assert len(sat.submitted) == 3
    assert outcome.classification is ErrorClassification.QUOTA_WAIT
    assert outcome.packages == ()
    assert outcome.batches == ()
    assert sat.downloaded == [PackageId("A")]  # fetched, but never delivered


def test_a_successful_child_then_a_non_clean_child_ingests_nothing() -> None:
    """The range is retried later; a partial delivery would be a silent half-run."""
    sat = SeqSat(PARTITIONED, _ok("A"), _vr(RequestState.ACCEPTED, "5011"))
    ingester = RecordingIngester()
    facade = SatDownloadClient(
        executor=build_uc(sat),
        ingester=ingester,
        clock=Clock(),
        versions=VersionInfo(satcfdi_version="26.8.0", application_version="0.1.0"),
    )

    result = facade.download_and_ingest(_query(datetime(2026, 1, 1), datetime(2026, 1, 2)))

    assert result == ()
    assert ingester.calls == []
