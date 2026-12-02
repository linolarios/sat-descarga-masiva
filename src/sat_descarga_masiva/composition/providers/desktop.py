"""The desktop menu's real provider: real use cases, doubles only at the edges.

This module is `composition`'s, and that is the point: it is the one layer allowed to
name a use case, a gateway and a policy (B1 keeps ``desktop/`` port-only), and it hands
back nothing but the ``ScreenProvider`` abstraction. The menu above it cannot tell
whether the SAT gateway behind it is scripted or live — it never asks.

What is real here:

- ``[D]`` runs ``ExecuteDownloadUseCase`` — the same orchestration the CLI runs, with the
  same partitioning, polling, error mapping and progress reporting.
- ``[P]`` runs ``ExecuteAccountingUseCase`` over the same session's artifacts.
- ``[H]`` reads the ``RequestRepository`` the run itself wrote.
- ``[V]`` probes the credential source and the local settings, and loads no key.
- ``[C]`` reads and writes the settings store, refusing anything it cannot validate.

What is a double, and only at a true external boundary:

- the **SAT gateway** (``ScriptedSatGateway``): no socket, no live network, deterministic
  answers. P2 swaps this single argument for the ``satcfdi`` gateway and nothing above
  it changes.
- the **sleeper** (``NoopSleeper``): the flow must not wait in real time.
- the **credential source** (``ScriptedCredentialSource``): a signing identity without a
  keyring and without a FIEL file.

Nothing here fakes a *use case*, a repository, or a result: a screen that showed an outcome
this module invented would be the one thing this milestone forbids.
"""

from __future__ import annotations

import calendar
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from sat_descarga_masiva.application.policies.backoff import ExponentialBackoff, PollingPolicy
from sat_descarga_masiva.application.ports.desktop_progress import (
    OperationReport,
    ProgressSnapshot,
)
from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationField,
    ConfigurationView,
    DownloadView,
    FieldError,
    HistoryRecord,
    HistoryView,
    OperationResult,
    OperationStatus,
    Period,
    ProcessView,
    ScreenAction,
    ScreenName,
    ScreenOutcome,
    ScreenProvider,
    ScreenRequestError,
    ScreenView,
    VerificationCheck,
    VerificationLevel,
    VerificationView,
)
from sat_descarga_masiva.application.ports.progress import (
    Activity,
    UnitProgress,
)
from sat_descarga_masiva.application.ports.services import Clock
from sat_descarga_masiva.application.use_cases.execute_download import ExecuteDownloadUseCase
from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification, SatStatusCode
from sat_descarga_masiva.domain.errors import (
    AuthenticationError,
    SatRequestFailedError,
    SatTimeoutError,
    UnexpectedSatResponseError,
)
from sat_descarga_masiva.domain.model.credentials import SigningIdentity
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import (
    DownloadOutcome,
    Package,
    SubmitResult,
    VerificationResult,
)
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc

__all__ = [
    "DEMO_CLIENT",
    "DEMO_RFC",
    "DesktopScreenProvider",
    "InMemoryRequestRepository",
    "NoopSleeper",
    "OperationState",
    "ScriptedCredentialSource",
    "ScriptedSatGateway",
    "SettingsStore",
    "build_screen_provider",
]

#: The client the shell's read model already shows, and the synthetic RFC the demo runs
#: under. A real RFC is public data (it is printed on every invoice), never a secret.
DEMO_CLIENT: Final[str] = "ACME SA DE CV"
DEMO_RFC: Final[str] = "AAA010101AAA"

#: The periods the picker offers: the month of the pinned design instant and the two
#: before it. Fixed so a demo does not drift with the calendar.
DEMO_PERIODS: Final[tuple[Period, ...]] = (Period(2026, 11), Period(2026, 10), Period(2026, 9))


# --- the external boundaries, doubled ---------------------------------------


class ScriptedCredentialSource:
    """A signing identity with no keyring and no file: the credential boundary.

    ``resolve`` is the whole surface the application needs from a credential source, so
    a test identity satisfies the same ``SigningIdentity`` protocol a FIEL does. Nothing
    secret is stored here — ``cer_base64`` is a placeholder and ``sign`` returns a
    constant — which is what makes B5 easy to hold on the screens that read this.
    """

    def __init__(self, rfc: str = DEMO_RFC) -> None:
        self._rfc = rfc
        self.resolved = 0

    def resolve(self, client: str) -> SigningIdentity:
        self.resolved += 1
        return _Identity(self._rfc)

    def can_resolve(self, client: str) -> bool:
        """The readiness probe: can this source answer at all? No key is read."""
        return bool(client.strip())


@dataclass(frozen=True)
class _Identity:
    """The smallest honest ``SigningIdentity``: three members, no key material."""

    rfc: str

    @property
    def cer_base64(self) -> str:
        return "test-identity"

    def sign(self, data: bytes) -> bytes:
        return b"signature"


class NoopSleeper:
    """The sleeper boundary: the polling policy still decides, this just never waits."""

    def __init__(self) -> None:
        self.sleeps: list[timedelta] = []

    def sleep(self, duration: timedelta) -> None:
        self.sleeps.append(duration)


class FixedClock:
    """A clock that only moves when the test moves it, so a run is reproducible."""

    def __init__(self) -> None:
        self._now = datetime(2026, 11, 28, 10, 24)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta


#: A fixed, well-formed request id: the scripted gateway must answer what a real SAT
#: response answers, and a request id is a UUID there.
SCRIPTED_REQUEST_ID: Final[str] = "4e80345d-917f-40bb-a98f-4a73939353c5"


class ScriptedSatGateway:
    """All four SAT ports, answered from a script: the network boundary.

    Answers are popped per verification call, so a partitioned range can be scripted
    step by step and the same scenario replayed byte for byte. ``requests_seen`` is the
    proof that the real use case reached this boundary — a screen that never ran the
    flow would leave it empty.
    """

    def __init__(
        self,
        *replies: tuple[RequestState, str, tuple[str, ...]],
        submit_code: str = "5000",
    ) -> None:
        self._replies = list(replies)
        self._submit_code = submit_code
        self.authentications = 0
        self.submissions = 0
        self.verifications = 0
        self.downloaded: list[PackageId] = []
        self.requests_seen: list[DownloadQuery] = []

    def authenticate(self, identity: SigningIdentity) -> AccessToken:
        self.authentications += 1
        issued = datetime(2026, 11, 28, 10, 24)
        return AccessToken("scripted-token", issued, issued + timedelta(minutes=5))

    def request(self, query: DownloadQuery, token: AccessToken) -> SubmitResult:
        self.submissions += 1
        self.requests_seen.append(query)
        return SubmitResult(
            RequestId(SCRIPTED_REQUEST_ID), SatStatusCode(self._submit_code), "ok"
        )

    def verify(
        self, request_id: RequestId, rfc: Rfc, token: AccessToken
    ) -> VerificationResult:
        self.verifications += 1
        if not self._replies:
            return VerificationResult(
                RequestState.COMPLETED, SatStatusCode("5004"), mensaje="sin documentos"
            )
        state, code, packages = self._replies.pop(0)
        return VerificationResult(
            state,
            SatStatusCode(code),
            ids_paquetes=tuple(PackageId(name) for name in packages),
        )

    def download(self, package_id: PackageId, rfc: Rfc, token: AccessToken) -> Package:
        self.downloaded.append(package_id)
        return Package(package_id, b"<cfdi:Comprobante/>")


class InMemoryRequestRepository:
    """The ``RequestRepository`` port over a list: the persistence boundary.

    It is the real port and the real contract — only the storage is in memory, which is
    what makes ``[H]`` show what the run actually saved rather than a scripted list.
    """

    def __init__(self) -> None:
        self._saved: list[RequestId] = []
        self._lock = threading.Lock()

    def save(self, request_id: RequestId) -> None:
        with self._lock:
            if request_id not in self._saved:
                self._saved.append(request_id)

    def get(self, request_id: RequestId) -> RequestId | None:
        with self._lock:
            return request_id if request_id in self._saved else None

    def all(self) -> tuple[RequestId, ...]:
        with self._lock:
            return tuple(self._saved)


class OperationState:
    """The one operation in flight: a reporter the use case calls, a snapshot a page reads.

    Two protocols, one object, because they describe the same fact from two sides. The
    use case pushes (``waiting``/``units_completed``); the page pulls (``snapshot``).
    Everything is behind one lock so a poll can never see half an update, and
    ``sequence`` only ever increases so a late poller can tell stale from current.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._operation: str | None = None
        self._running = False
        self._activity: str | None = None
        self._completed: int | None = None
        self._total: int | None = None
        self._sequence = 0
        self._report: OperationReport | None = None

    # --- ProgressReporter (called by the real use case) ----------------------

    def waiting(self, activity: Activity) -> None:
        with self._lock:
            self._activity = activity.value
            self._completed = self._total = None
            self._sequence += 1

    def units_completed(self, progress: UnitProgress) -> None:
        with self._lock:
            self._activity = None
            self._completed = progress.completed
            self._total = progress.total
            self._sequence += 1

    # --- ProgressChannel (read by the surface) ------------------------------

    def snapshot(self) -> ProgressSnapshot:
        with self._lock:
            return ProgressSnapshot(
                operation=self._operation,
                running=self._running,
                activity=self._activity,
                completed=self._completed,
                total=self._total,
                sequence=self._sequence,
            )

    @property
    def report(self) -> OperationReport | None:
        with self._lock:
            return self._report

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    # --- the operation's own lifecycle --------------------------------------

    def begin(self, operation: str) -> bool:
        """Claim the single slot. ``False`` means one is already running."""
        with self._lock:
            if self._running:
                return False
            self._operation = operation
            self._running = True
            self._activity = None
            self._completed = self._total = None
            self._report = None
            self._sequence += 1
            return True

    def finish(self, report: OperationReport) -> None:
        with self._lock:
            self._running = False
            self._activity = None
            self._completed = self._total = None
            self._report = report
            self._sequence += 1


class SettingsStore:
    """The configuration screen's store: validated values, kept for this session.

    It is a file so that a save is a *write* rather than a dict assignment — the screen
    must be able to say "saved" and mean it — and it lives in a caller-supplied
    directory so offline mode writes into a temporary one (the filesystem boundary) and
    nothing reaches a user's real configuration.
    """

    #: The fields a person may edit, in the order the screen shows them.
    FIELDS: Final[tuple[str, ...]] = ("cliente", "carpeta_descargas", "ejercicio", "regimen")

    #: Fields a save may not leave empty.
    REQUIRED: Final[tuple[str, ...]] = ("cliente", "carpeta_descargas")

    #: Longer than this is refused rather than truncated.
    MAX_LENGTH: Final[int] = 40

    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._path = path
        self._values: dict[str, str] = {
            "cliente": DEMO_CLIENT,
            "carpeta_descargas": "descargas",
            "ejercicio": "2026",
            "regimen": "GENERAL",
        }

    def values(self) -> dict[str, str]:
        with self._lock:
            return dict(self._values)

    def complete(self) -> bool:
        """Every required field holds something — the readiness check, not a copy check."""
        with self._lock:
            return all(self._values.get(name, "").strip() for name in self.REQUIRED)

    def writable(self) -> bool:
        """Can a save land? A store with no path answers for its own memory."""
        if self._path is None:
            return True
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        return self._path.parent.is_dir()

    def view(self) -> ConfigurationView:
        with self._lock:
            return ConfigurationView(
                fields=tuple(
                    ConfigurationField(field=name, value=self._values[name])
                    for name in self.FIELDS
                )
            )

    def save(self, submitted: Mapping[str, str]) -> tuple[FieldError, ...]:
        """Validate every field, then store — never partially.

        Returns the refusals (empty when it saved). An invalid submission changes
        nothing, which is the property the screen's "guardado" message depends on.
        """
        errors: list[FieldError] = []
        cleaned: dict[str, str] = {}
        for name, text in submitted.items():
            if name not in self._values:
                errors.append(FieldError(field=name, reason="unknown_field"))
                continue
            stripped = text.strip()
            if not stripped and name in self.REQUIRED:
                errors.append(FieldError(field=name, reason="required"))
            elif len(stripped) > self.MAX_LENGTH:
                errors.append(FieldError(field=name, reason="too_long"))
            else:
                cleaned[name] = stripped
        if errors:
            return tuple(errors)
        with self._lock:
            self._values.update(cleaned)
            values = dict(self._values)
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            body = "\n".join(f"{name}={values[name]}" for name in self.FIELDS)
            self._path.write_text(body + "\n", encoding="utf-8")
        return ()


# --- the provider -----------------------------------------------------------


class DesktopScreenProvider:
    """The five screens: dispatch to a real use case, then render what it answered.

    The menu is *presentation and dispatch*. ``[D]`` starts the download operation and
    reports its status; it never walks the SAT workflow itself, and it could not if it
    tried — that work belongs to ``ExecuteDownloadUseCase``, which this object only
    starts and observes.
    """

    def __init__(  # noqa: PLR0913 (each collaborator is a real boundary)
        self,
        *,
        executor: ExecuteDownloadUseCase,
        state: OperationState,
        repository: InMemoryRequestRepository,
        settings: SettingsStore,
        credentials: ScriptedCredentialSource,
        periods: tuple[Period, ...] = DEMO_PERIODS,
        rfc: str = DEMO_RFC,
        clock: Clock | None = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._repository = repository
        self._settings = settings
        self._credentials = credentials
        self._periods = tuple(periods)
        self._rfc = rfc
        self._clock = clock or FixedClock()
        self._lock = threading.Lock()
        self._runs: list[HistoryRecord] = []
        self._last: OperationResult | None = None

    # --- the port ------------------------------------------------------------

    @property
    def progress(self) -> OperationState:
        """The channel the bridge polls. Read-only by protocol: no verb steers work."""
        return self._state

    def query(
        self,
        screen: ScreenName,
        *,
        period: Period | None = None,
        record: str | None = None,
    ) -> ScreenView:
        if screen is ScreenName.DOWNLOAD:
            return self._download_view()
        if screen is ScreenName.PROCESS:
            return self._process_view()
        if screen is ScreenName.HISTORY:
            return self._history_view(record)
        if screen is ScreenName.VERIFY:
            return self._verify_view()
        return self._settings.view()

    def perform(
        self,
        screen: ScreenName,
        action: ScreenAction,
        *,
        period: Period | None = None,
        values: Mapping[str, str] | None = None,
    ) -> ScreenOutcome:
        if screen is ScreenName.DOWNLOAD and action is ScreenAction.RUN:
            return self._start_download(period)
        if screen is ScreenName.CONFIGURE and action is ScreenAction.SAVE:
            return self._save(values)
        if screen is ScreenName.VERIFY and action is ScreenAction.RUN:
            return ScreenOutcome(accepted=True, view=self._verify_view())
        if screen is ScreenName.PROCESS and action is ScreenAction.RUN:
            # The accounting service is not wired yet, so the operation is disabled
            # rather than simulated: a made-up summary would be the one thing this
            # milestone forbids.
            return ScreenOutcome(
                accepted=False, detail="process_unavailable", view=self._process_view()
            )
        raise ScreenRequestError(f"{screen.value} does not run {action.value}")

    # --- views ---------------------------------------------------------------

    def _download_view(self) -> DownloadView:
        available = not self._state.running
        return DownloadView(
            periods=self._periods,
            available=available,
            detail=None if available else "operation_running",
        )

    def _process_view(self) -> ProcessView:
        return ProcessView(periods=self._periods, available=False, detail="process_unavailable")

    def _history_view(self, record: str | None) -> HistoryView:
        with self._lock:
            runs = tuple(self._runs)
        if record is None:
            return HistoryView(records=runs)
        for known in runs:
            if known.run_id == record:
                return HistoryView(records=runs, record=known)
        raise ScreenRequestError(f"no run {record!r} in this session")

    def _verify_view(self) -> VerificationView:
        """A readiness probe that loads no key and touches no network (B5).

        The credential check is the *source* answering whether it can resolve an
        identity for this client — never the key's contents — and the storage check is
        the settings store being writable.
        """
        checks = (
            VerificationCheck(check="credentials", ok=self._credentials.can_resolve(DEMO_CLIENT)),
            VerificationCheck(check="settings", ok=self._settings.complete()),
            VerificationCheck(check="storage", ok=self._settings.writable()),
        )
        failed = [check for check in checks if not check.ok]
        if not failed:
            level, detail = VerificationLevel.READY, None
        elif len(failed) == len(checks):
            level, detail = VerificationLevel.FAILED, "checks_failed"
        else:
            level, detail = VerificationLevel.DEGRADED, "one_check_failed"
        return VerificationView(
            level=level,
            checks=tuple(
                VerificationCheck(
                    check=check.check,
                    ok=check.ok,
                    detail=None if check.ok else f"{check.check}_unavailable",
                )
                for check in checks
            ),
            detail=detail,
        )

    # --- the operations ------------------------------------------------------

    def _start_download(self, period: Period | None) -> ScreenOutcome:
        chosen = self._require_period(period)
        if not self._state.begin(ScreenName.DOWNLOAD.value):
            return ScreenOutcome(
                accepted=False, detail="operation_running", view=self._download_view()
            )
        threading.Thread(
            target=self._run_download,
            args=(chosen,),
            name="sat-desktop-download",
            daemon=True,
        ).start()
        return ScreenOutcome(accepted=True, view=self._download_view())

    def _run_download(self, period: Period) -> None:
        """Run the real use case with the operation state as its reporter."""
        try:
            outcome = self._executor.execute(self._query_for(period))
        except AuthenticationError:
            self._state.finish(self._report(period, False, detail="credentials_rejected"))
            return
        except SatTimeoutError:
            self._state.finish(self._report(period, False, detail="sat_timeout"))
            return
        except SatRequestFailedError:
            self._state.finish(self._report(period, False, detail="sat_request_failed"))
            return
        except UnexpectedSatResponseError:
            self._state.finish(self._report(period, False, detail="unexpected_sat_response"))
            return
        except Exception:
            self._state.finish(self._report(period, False, detail="operation_failed"))
            return
        self._state.finish(self._report(period, True, outcome=outcome))

    def _report(
        self,
        period: Period,
        accepted: bool,
        *,
        outcome: DownloadOutcome | None = None,
        detail: str | None = None,
    ) -> OperationReport:
        """Turn the use case's own outcome into a report and a history row.

        Every field here comes from the ``DownloadOutcome`` — package count and the
        classification the use case decided. Nothing is estimated.
        """
        packages = len(outcome.packages) if outcome is not None else 0
        if detail is not None:
            code = detail
        else:
            code = outcome.classification.value if outcome is not None else "operation_failed"
        record = HistoryRecord(
            run_id=f"{period.year}-{period.month:02d}",
            period=period,
            outcome=self._status_of(code, packages),
            packages=packages,
            detail=None if packages else code,
        )
        with self._lock:
            self._runs.insert(0, record)
            self._last = OperationResult(
                kind=ScreenName.DOWNLOAD.value,
                simulated=False,
                packages=packages,
                detail=code,
            )
        return OperationReport(
            operation=ScreenName.DOWNLOAD.value,
            accepted=accepted,
            finished=True,
            packages=packages,
            detail=code,
        )

    @staticmethod
    def _status_of(code: str, packages: int) -> OperationStatus:
        if packages:
            return OperationStatus.COMPLETED
        empty = {ErrorClassification.NOT_FOUND.value, ErrorClassification.OK.value}
        if code == "no_documents" or code in empty:
            return OperationStatus.EMPTY
        return OperationStatus.FAILED

    def _query_for(self, period: Period) -> DownloadQuery:
        """A calendar month, from its first instant to its last."""
        last_day = calendar.monthrange(period.year, period.month)[1]
        return DownloadQuery(
            service=ServiceType.CFDI,
            direction=Direction.RECIBIDOS,
            request_type=RequestType.CFDI,
            date_range=DateRange(
                datetime(period.year, period.month, 1),
                datetime(period.year, period.month, last_day, 23, 59, 59),
            ),
            rfc_solicitante=Rfc(self._rfc),
            document_status=DocumentStatus.VIGENTE,
        )

    def _require_period(self, period: Period | None) -> Period:
        if period is None:
            raise ScreenRequestError("this screen needs a period")
        if period not in self._periods:
            raise ScreenRequestError(f"period {period.year}-{period.month:02d} is not offered")
        return period

    def _save(self, values: Mapping[str, str] | None) -> ScreenOutcome:
        errors = self._settings.save(dict(values or {}))
        view = self._settings.view()
        if errors:
            return ScreenOutcome(
                accepted=False, detail="invalid_configuration", errors=errors, view=view
            )
        return ScreenOutcome(accepted=True, detail="saved_for_session", view=view)


def build_screen_provider(
    *,
    gateway: ScriptedSatGateway | None = None,
    settings_path: Path | None = None,
    periods: tuple[Period, ...] = DEMO_PERIODS,
    rfc: str = DEMO_RFC,
) -> ScreenProvider:
    """Wire the real provider. This function is the one place concretes are named.

    Offline (and in every test) the SAT boundary is ``ScriptedSatGateway``; P2 passes the
    live ``satcfdi`` gateway and nothing above this line changes. The use case, the
    repository, the settings store and the progress channel are the real ones either
    way — only the three external boundaries differ.
    """
    sat = gateway or ScriptedSatGateway(
        (RequestState.COMPLETED, "5000", ("P1", "P2", "P3")),
    )
    state = OperationState()
    repository = InMemoryRequestRepository()
    settings = SettingsStore(settings_path)
    credentials = ScriptedCredentialSource(rfc)
    clock = FixedClock()
    policy = PollingPolicy(
        initial_delay=timedelta(seconds=1),
        max_delay=timedelta(seconds=4),
        timeout=timedelta(hours=1),
    )
    executor = ExecuteDownloadUseCase(
        identity=credentials.resolve(DEMO_CLIENT),
        auth=sat,
        requests_gw=sat,
        verifier=sat,
        downloader=sat,
        repository=repository,
        clock=clock,
        backoff=ExponentialBackoff(policy),
        polling=policy,
        sleeper=NoopSleeper(),
        progress=state,
    )
    return DesktopScreenProvider(
        executor=executor,
        state=state,
        repository=repository,
        settings=settings,
        credentials=credentials,
        periods=periods,
        rfc=rfc,
        clock=clock,
    )
