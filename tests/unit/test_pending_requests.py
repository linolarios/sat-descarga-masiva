"""A SAT request that was never resolved is resumed, not duplicated."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from sat_descarga_masiva.application.policies.backoff import ImmediateBackoff, PollingPolicy
from sat_descarga_masiva.application.progress import NullProgressReporter
from sat_descarga_masiva.application.use_cases.execute_download import ExecuteDownloadUseCase
from sat_descarga_masiva.domain.enums.catalog import Direction, RequestType, ServiceType
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import SatStatusCode
from sat_descarga_masiva.domain.errors import SatRequestFailedError, SatTimeoutError
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import Package, SubmitResult, VerificationResult
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc
from sat_descarga_masiva.infrastructure.persistence.pending_requests import (
    FilePendingRequestLedger,
)

RID = "4e80345d-917f-40bb-a98f-4a73939353c5"
OTHER = "5f91456e-a28f-41cc-b9a0-5b84a4a464d6"


class _Clock:
    """Each reading is an hour later, so a poll loop outlives any deadline."""

    def __init__(self) -> None:
        self._now = datetime(2026, 1, 1)

    def now(self) -> datetime:
        current = self._now
        self._now += timedelta(hours=1)
        return current


class _Sleeper:
    def sleep(self, duration: timedelta) -> None:
        return None


class _Auth:
    def authenticate(self, identity: object) -> AccessToken:
        now = datetime(2026, 1, 1)
        return AccessToken("t", now, now + timedelta(minutes=5))


class _Requests:
    def __init__(self, ids: tuple[str, ...] = (RID,)) -> None:
        self.ids = list(ids)
        self.submitted = 0

    def request(self, query: object, token: object) -> SubmitResult:
        self.submitted += 1
        return SubmitResult(RequestId(self.ids.pop(0)), SatStatusCode("5000"), "ok")


class _Verifier:
    """Answers with a scripted state per call and records which request it was asked about."""

    def __init__(self, state: RequestState, code: str = "5000") -> None:
        self.state = state
        self.code = code
        self.asked: list[str] = []

    def verify(self, request_id: RequestId, rfc: object, token: object) -> VerificationResult:
        self.asked.append(request_id.value)
        packages = (PackageId(f"{RID}_01"),) if self.state is RequestState.COMPLETED else ()
        return VerificationResult(self.state, SatStatusCode(self.code), ids_paquetes=packages)


class _Downloader:
    def download(self, package_id: PackageId, rfc: object, token: object) -> Package:
        return Package(package_id, b"PK\x03\x04zip")


class _Repo:
    def save(self, request_id: object) -> None: ...
    def get(self, request_id: object) -> None:
        return None


class _Identity:
    rfc = "AAA010101AAA"
    cer_base64 = "x"

    def sign(self, data: bytes) -> bytes:
        return b"sig"


def _query(month: int = 1) -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, month, 1), datetime(2026, month, 28)),
        rfc_solicitante=Rfc("AAA010101AAA"),
    )


def _use_case(
    requests: _Requests, verifier: _Verifier, ledger: FilePendingRequestLedger
) -> ExecuteDownloadUseCase:
    return ExecuteDownloadUseCase(
        identity=_Identity(),
        auth=_Auth(),
        requests_gw=requests,
        verifier=verifier,
        downloader=_Downloader(),
        repository=_Repo(),
        clock=_Clock(),
        backoff=ImmediateBackoff(),
        polling=PollingPolicy(timedelta(seconds=1), timedelta(seconds=1)),
        sleeper=_Sleeper(),
        progress=NullProgressReporter(),
        pending=ledger,
    )


def test_an_unresolved_request_is_resumed_by_the_next_launch_without_a_duplicate(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".solicitudes-pendientes.json"
    first = _Requests()
    with pytest.raises(SatTimeoutError):
        _use_case(
            first, _Verifier(RequestState.PROCESSING), FilePendingRequestLedger(path)
        ).execute(_query())
    assert first.submitted == 1
    assert path.is_file(), "the unresolved id outlives the process"

    # A new launch: new objects, same file.
    second = _Requests((OTHER,))
    verifier = _Verifier(RequestState.COMPLETED)
    outcome = _use_case(second, verifier, FilePendingRequestLedger(path)).execute(_query())

    assert second.submitted == 0, "no identical request is sent to the SAT"
    assert verifier.asked == [RID], "the earlier request is the one polled"
    assert outcome.request_id == RequestId(RID)
    assert len(outcome.batches) == 1
    assert not path.exists(), "a finished request is forgotten"


def test_another_query_never_resumes_a_request_that_is_not_its_own(tmp_path: Path) -> None:
    path = tmp_path / ".solicitudes-pendientes.json"
    with pytest.raises(SatTimeoutError):
        _use_case(
            _Requests(), _Verifier(RequestState.PROCESSING), FilePendingRequestLedger(path)
        ).execute(_query(1))

    other = _Requests((OTHER,))
    _use_case(other, _Verifier(RequestState.COMPLETED), FilePendingRequestLedger(path)).execute(
        _query(2)
    )

    assert other.submitted == 1


def test_a_terminal_refusal_forgets_the_request_so_a_retry_submits_a_new_one(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".solicitudes-pendientes.json"
    with pytest.raises(SatRequestFailedError):
        _use_case(
            _Requests(), _Verifier(RequestState.REJECTED), FilePendingRequestLedger(path)
        ).execute(_query())
    assert not path.exists()

    retry = _Requests((OTHER,))
    _use_case(retry, _Verifier(RequestState.COMPLETED), FilePendingRequestLedger(path)).execute(
        _query()
    )
    assert retry.submitted == 1


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"k": 5}'])
def test_a_damaged_ledger_means_nothing_is_pending(tmp_path: Path, content: str) -> None:
    path = tmp_path / ".solicitudes-pendientes.json"
    path.write_text(content, encoding="utf-8")

    assert FilePendingRequestLedger(path).recall(_query()) is None


def test_a_ledger_that_cannot_be_written_never_fails_the_download(tmp_path: Path) -> None:
    ledger = FilePendingRequestLedger(tmp_path / "missing-folder" / "ledger.json")

    ledger.remember(_query(), RequestId(RID))

    assert ledger.recall(_query()) is None
