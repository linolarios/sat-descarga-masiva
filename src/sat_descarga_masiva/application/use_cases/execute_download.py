"""Orchestrates the async workflow through ports only (no auth, sleep, network here)."""

from __future__ import annotations

from dataclasses import replace

from sat_descarga_masiva.application.policies.backoff import PollingPolicy
from sat_descarga_masiva.application.policies.download import split_date_range
from sat_descarga_masiva.application.policies.sat_status import classify_verification
from sat_descarga_masiva.application.ports.gateways import (
    AuthenticationGateway,
    DownloadGateway,
    RequestGateway,
    VerificationGateway,
)
from sat_descarga_masiva.application.ports.persistence import (
    PendingRequestLedger,
    RequestRepository,
)
from sat_descarga_masiva.application.ports.progress import (
    Activity,
    ProgressReporter,
    UnitProgress,
)
from sat_descarga_masiva.application.ports.services import (
    BackoffStrategy,
    Clock,
    Sleeper,
)
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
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
    RequestPackages,
    VerificationResult,
)
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import RequestId, Rfc

# Actions that end the poll loop without an error: proceed, or a clean terminal
# (nothing found / limit reached) that yields no packages.
_CLEAN_TERMINALS = frozenset(
    {
        ErrorClassification.OK,
        ErrorClassification.NOT_FOUND,
        ErrorClassification.PARTITION,
        ErrorClassification.QUOTA_WAIT,
    }
)

# Answers that end a logical range successfully. PARTITION is deliberately absent:
# it is an unresolved action that the range resolver must subdivide, not a result.
_CLEAN_RESULTS = frozenset({ErrorClassification.OK, ErrorClassification.NOT_FOUND})


class ExecuteDownloadUseCase:
    """One download run over SAT ports.

    ``progress`` is a passive observer (§7b): the run never branches on what was
    reported, so no reporting implementation — including a broken one — can change
    the outcome, the amounts, or the order of the work.
    """

    def __init__(  # noqa: PLR0913 (each collaborator is a real boundary)
        self,
        *,
        identity: SigningIdentity,
        auth: AuthenticationGateway,
        requests_gw: RequestGateway,
        verifier: VerificationGateway,
        downloader: DownloadGateway,
        repository: RequestRepository,
        clock: Clock,
        backoff: BackoffStrategy,
        polling: PollingPolicy,
        sleeper: Sleeper,
        progress: ProgressReporter,
        pending: PendingRequestLedger | None = None,
    ) -> None:
        self._pending = pending
        self._identity = identity
        self._auth = auth
        self._requests = requests_gw
        self._verifier = verifier
        self._downloader = downloader
        self._repository = repository
        self._clock = clock
        self._backoff = backoff
        self._polling = polling
        self._sleeper = sleeper
        self._progress = progress

    def execute(self, query: DownloadQuery) -> DownloadOutcome:
        """Run the workflow, partitioning the range whenever SAT demands it (5003)."""
        return self._resolve_range(query)

    def _resolve_range(self, query: DownloadQuery) -> DownloadOutcome:
        """Resolve one logical range, subdividing it while SAT answers PARTITION.

        A clean answer ends this range. PARTITION is an unresolved *action*, not
        provenance: once every child resolves, the parent reports OK (if any
        child had packages) or NOT_FOUND — never PARTITION. At the one-calendar-day
        floor the range cannot be split any further, so PARTITION is returned
        untouched and the caller must treat the range as non-clean.
        """
        outcome = self._run_once(query)
        if outcome.classification is not ErrorClassification.PARTITION:
            return outcome
        halves = split_date_range(query.date_range)
        if halves is None:
            return outcome
        left = self._resolve_range(replace(query, date_range=halves[0]))
        if left.classification not in _CLEAN_RESULTS:
            # Fail fast and discard whatever the resolved sibling had produced:
            # the range will be retried as a whole (§7).
            return left
        right = self._resolve_range(replace(query, date_range=halves[1]))
        if right.classification not in _CLEAN_RESULTS:
            return right
        merged = (
            ErrorClassification.OK
            if ErrorClassification.OK in (left.classification, right.classification)
            else ErrorClassification.NOT_FOUND
        )
        return DownloadOutcome(
            request_id=right.request_id,
            state=right.state,
            classification=merged,
            batches=left.batches + right.batches,
        )

    def _run_once(self, query: DownloadQuery) -> DownloadOutcome:
        """One SAT request: auth -> submit -> verify -> download its packages."""
        self._progress.waiting(Activity.CHECKING_CREDENTIALS)
        token = self._auth.authenticate(self._identity)
        # A request this query already submitted and never saw resolved is still the SAT's to
        # finish: keep polling it instead of sending an identical duplicate.
        request_id = self._pending.recall(query) if self._pending is not None else None
        if request_id is None:
            self._progress.waiting(Activity.SUBMITTING_REQUEST)
            submitted = self._requests.request(query, token)
            request_id = submitted.request_id
            if request_id is None:
                # Technical failure, not an expected SAT outcome:
                # the request must carry an id or the workflow cannot resume/track it.
                raise UnexpectedSatResponseError(
                    "SAT request returned no request id",
                    cod_estatus=submitted.cod_estatus.value,
                    mensaje=submitted.mensaje,
                )
            if self._pending is not None:
                self._pending.remember(query, request_id)
        self._repository.save(request_id)

        try:
            verification = self._wait_for_resolution(request_id, query.rfc_solicitante, token)
        except SatTimeoutError:
            # Still unresolved: the id stays remembered so the next attempt resumes it.
            raise
        except Exception:
            # A terminal answer (rejected, failed, expired): the id is dead, so a retry must
            # submit a fresh request rather than resume this one forever.
            self._forget(query)
            raise
        classification = classify_verification(verification)
        if classification is not ErrorClassification.OK:
            self._forget(query)
            # A real SAT answer with no packages to fetch. WHICH answer it is
            # (nothing found / partition the range / quota exhausted) lives on
            # the classification; package count must never encode it.
            return DownloadOutcome(
                request_id=request_id,
                state=verification.state,
                classification=classification,
                batches=(),
            )
        packages: list[Package] = []
        total = len(verification.ids_paquetes)
        if total:
            self._progress.waiting(Activity.DOWNLOADING_PACKAGES)
            self._progress.units_completed(UnitProgress(completed=0, total=total))
        for package_id in verification.ids_paquetes:
            packages.append(self._downloader.download(package_id, query.rfc_solicitante, token))
            self._progress.units_completed(UnitProgress(completed=len(packages), total=total))
        self._forget(query)
        return DownloadOutcome(
            request_id=request_id,
            state=verification.state,
            classification=classification,
            batches=(RequestPackages(request_id, tuple(packages)),) if packages else (),
        )

    def _forget(self, query: DownloadQuery) -> None:
        if self._pending is not None:
            self._pending.forget(query)

    def _wait_for_resolution(
        self, request_id: RequestId, rfc: Rfc, token: AccessToken
    ) -> VerificationResult:
        """Poll until classification resolves the request, honoring backoff and the timeout."""
        attempt = 0
        deadline = self._clock.now() + self._polling.timeout
        while True:
            self._progress.waiting(Activity.POLLING)
            result = self._verifier.verify(request_id, rfc, token)
            action = classify_verification(result)
            if action is ErrorClassification.RETRY:
                if self._clock.now() >= deadline:
                    raise SatTimeoutError("verification did not resolve before the deadline")
                self._sleeper.sleep(self._backoff.delay(attempt))
                attempt += 1
                continue
            if action in _CLEAN_TERMINALS:
                return result
            raise _terminal_failure(action, result)


def _terminal_failure(action: ErrorClassification, result: VerificationResult) -> Exception:
    """Build the secret-free exception for a permanent SAT outcome (AGENT.md 6a)."""
    cod = result.cod_estatus.value
    if action is ErrorClassification.AUTHENTICATION:
        return AuthenticationError(
            f"SAT rejected the credentials or certificate "
            f"(EstadoSolicitud {int(result.state)}, CodEstatus {cod})"
        )
    return SatRequestFailedError(
        f"SAT reported a terminal failure (EstadoSolicitud {int(result.state)}, CodEstatus {cod})",
        estado_solicitud=int(result.state),
        cod_estatus=cod,
        mensaje=result.mensaje,
    )
