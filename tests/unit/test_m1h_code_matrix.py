"""M1-H (R4): the complete SAT code/action matrix, pinned by semantics.

Every row asserts the terminal *action* — raise vs outcome, whether polling
waited, whether a package was fetched — so no future change can re-collapse
distinct SAT answers into "empty result" (§7).
"""

from __future__ import annotations

from dataclasses import dataclass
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
from sat_descarga_masiva.domain.enums.sat_status import (
    ErrorClassification,
    SatStatusCode,
    classify_state,
)
from sat_descarga_masiva.domain.errors import (
    AuthenticationError,
    SatRequestFailedError,
    SatTimeoutError,
)
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import Package, SubmitResult, VerificationResult
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc

RID = "4e80345d-917f-40bb-a98f-4a73939353c5"
TOKEN_SECRET = "SUPERSECRET-TOKEN"
PKG = PackageId("PKG-1")


class Clock:
    def now(self) -> datetime:
        return datetime(2026, 1, 1)


class AdvancingClock:
    """Every poll sees a later now, so a RETRY loop outlives its deadline."""

    def __init__(self) -> None:
        self._now = datetime(2026, 1, 1)

    def now(self) -> datetime:
        current = self._now
        self._now += timedelta(hours=1)
        return current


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


class OneShotSat:
    """Always answers the same verdict; counts what the flow actually did."""

    def __init__(self, verification: VerificationResult) -> None:
        self._verification = verification
        self.submissions = 0
        self.verify_calls = 0
        self.downloaded: list[PackageId] = []

    def authenticate(self, identity: object) -> AccessToken:
        now = datetime(2026, 1, 1)
        return AccessToken(TOKEN_SECRET, now, now + timedelta(minutes=5))

    def request(self, query: object, token: object) -> SubmitResult:
        self.submissions += 1
        return SubmitResult(RequestId(RID), SatStatusCode("5000"), "ok")

    def verify(self, request_id: RequestId, rfc: object, token: object) -> VerificationResult:
        self.verify_calls += 1
        return self._verification

    def download(self, package_id: PackageId, rfc: object, token: object) -> Package:
        self.downloaded.append(package_id)
        return Package(package_id, b"SECRET-ZIP-BYTES")


def build_uc(
    sat: OneShotSat, *, clock: object | None = None, sleeper: Sleeper | None = None
) -> ExecuteDownloadUseCase:
    return ExecuteDownloadUseCase(
        identity=Identity(),
        auth=sat,
        requests_gw=sat,
        verifier=sat,
        downloader=sat,
        repository=Repo(),
        clock=clock if clock is not None else Clock(),
        backoff=ImmediateBackoff(),
        polling=PollingPolicy(timedelta(seconds=1), timedelta(seconds=1)),
        sleeper=sleeper if sleeper is not None else Sleeper(),
        progress=NullProgressReporter(),
    )


def _one_day() -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, 1, 5), datetime(2026, 1, 5, 23, 59, 59)),
        rfc_solicitante=Rfc("AAA010101AAA"),
        document_status=DocumentStatus.VIGENTE,
    )


# --- the matrix: one row per real SAT answer, pinned by action not by count ---


@dataclass(frozen=True)
class Row:
    code: str
    state: RequestState
    classification: ErrorClassification
    raises: type[Exception] | None
    downloads: bool
    clean: bool


_AUTH = AuthenticationError
_FAILED = SatRequestFailedError

MATRIX: tuple[Row, ...] = (
    # clean success
    Row("5000", RequestState.COMPLETED, ErrorClassification.OK, None, True, True),
    # clean empty: a real, successful "nothing for this range"
    Row("5004", RequestState.COMPLETED, ErrorClassification.NOT_FOUND, None, False, True),
    # partition required, but this is a single day: unresolvable, non-clean
    Row("5003", RequestState.ACCEPTED, ErrorClassification.PARTITION, None, False, False),
    # quota exhausted: terminal for this run, resumable later
    Row("5011", RequestState.ACCEPTED, ErrorClassification.QUOTA_WAIT, None, False, False),
    # duplicate active request: stops this run, never "nothing found"
    Row("5005", RequestState.ACCEPTED, ErrorClassification.DUPLICATE, _FAILED, False, False),
    # lifetime / malformed-request failures
    Row("5002", RequestState.ACCEPTED, ErrorClassification.FATAL, _FAILED, False, False),
    Row("301", RequestState.REJECTED, ErrorClassification.FATAL, _FAILED, False, False),
    Row("302", RequestState.REJECTED, ErrorClassification.FATAL, _FAILED, False, False),
    Row("303", RequestState.ERROR, ErrorClassification.FATAL, _FAILED, False, False),
    # credentials / certificate rejected
    Row("300", RequestState.ERROR, ErrorClassification.AUTHENTICATION, _AUTH, False, False),
    Row("304", RequestState.ERROR, ErrorClassification.AUTHENTICATION, _AUTH, False, False),
    Row("305", RequestState.ERROR, ErrorClassification.AUTHENTICATION, _AUTH, False, False),
)


@pytest.mark.parametrize("row", MATRIX, ids=lambda row: f"{row.code}-{row.state.name}")
def test_each_sat_answer_has_one_pinned_action(row: Row) -> None:
    sat = OneShotSat(VerificationResult(row.state, SatStatusCode(row.code), ids_paquetes=(PKG,)))
    sleeper = Sleeper()
    uc = build_uc(sat, sleeper=sleeper)

    if row.raises is not None:
        with pytest.raises(row.raises) as excinfo:
            uc.execute(_one_day())
        assert TOKEN_SECRET not in str(excinfo.value)
        assert TOKEN_SECRET not in repr(excinfo.value)
        assert sat.submissions == 1
        assert sat.downloaded == []  # a failure never fetches a package
        assert excinfo.value is not None
    else:
        outcome = uc.execute(_one_day())
        assert outcome.classification is row.classification
        assert bool(outcome.batches) is row.downloads
        assert (len(outcome.packages) == 1) is row.downloads
        assert sat.downloaded == ([PKG] if row.downloads else [])
        assert outcome.state is row.state

    assert (row.classification in (ErrorClassification.OK, ErrorClassification.NOT_FOUND)) is (
        row.clean
    )


def test_5005_duplicate_is_never_reported_as_an_empty_result() -> None:
    """The duplicate answer is non-clean and must not be confused with 5004."""
    sat = OneShotSat(VerificationResult(RequestState.ACCEPTED, SatStatusCode("5005")))
    with pytest.raises(SatRequestFailedError) as excinfo:
        build_uc(sat).execute(_one_day())

    assert excinfo.value.cod_estatus == "5005"
    assert SatStatusCode("5005").classification is ErrorClassification.DUPLICATE
    assert SatStatusCode("5004").classification is ErrorClassification.NOT_FOUND


def test_400_is_retried_until_the_deadline_then_times_out() -> None:
    """404 is "error no controlado": retryable, not a terminal answer."""
    sat = OneShotSat(VerificationResult(RequestState.PROCESSING, SatStatusCode("404")))
    sleeper = Sleeper()
    with pytest.raises(SatTimeoutError):
        build_uc(sat, clock=AdvancingClock(), sleeper=sleeper).execute(_one_day())

    assert sat.verify_calls > 1
    assert len(sleeper.sleeps) == sat.verify_calls - 1  # waited between every poll
    assert sat.downloaded == []


def test_an_unknown_code_falls_back_to_the_request_state() -> None:
    """An OPEN vocabulary must not crash the client on a code it never saw."""
    sat = OneShotSat(VerificationResult(RequestState.COMPLETED, SatStatusCode("5999")))
    outcome = build_uc(sat).execute(_one_day())
    assert outcome.classification is ErrorClassification.OK


@pytest.mark.parametrize("state", [RequestState.ERROR, RequestState.REJECTED, RequestState.EXPIRED])
def test_a_bare_5000_still_resolves_through_the_state(state: RequestState) -> None:
    sat = OneShotSat(VerificationResult(state, SatStatusCode("5000")))
    with pytest.raises(SatRequestFailedError) as excinfo:
        build_uc(sat).execute(_one_day())
    assert excinfo.value.estado_solicitud == int(state)
    assert classify_state(state) is ErrorClassification.FATAL


def test_package_repr_never_exposes_content() -> None:
    """Secret-safety for the result side: a package repr is size-only."""
    sat = OneShotSat(
        VerificationResult(RequestState.COMPLETED, SatStatusCode("5000"), ids_paquetes=(PKG,))
    )
    outcome = build_uc(sat).execute(_one_day())
    package_repr = repr(outcome.packages[0])
    assert "SECRET-ZIP-BYTES" not in package_repr
    assert f"bytes={len(b'SECRET-ZIP-BYTES')}" in package_repr
    assert TOKEN_SECRET not in repr(outcome)
