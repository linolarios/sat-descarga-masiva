"""Composition root for SAT access: the one graph both download surfaces are built from.

This is the one module that may name ``satcfdi``: ``cli/`` may not, and the engine must not, so
the SAT environment a word in argv (or a launcher flag) selects has to be turned into a real
:class:`satcfdi.pacs.sat.Environment` *here*.

Two entry points, one body:

- :func:`build_downloader` — the standalone downloader (``SAT-Descargar``). The password
  arrives from the caller, because a terminal can ask.
- :func:`build_desktop_client` — one window run. The password is the client's own entry in the
  OS keyring, because a window cannot.

Both are plumbing around :func:`_wired`, which is the *only* place the use case, the
ingester, the manifest builder and the retry policy are assembled — so a frozen CLI and a live
screen cannot drift into two different downloads. That was not always true: until this change
the window built its own executor, its own manifest (with literal versions) and its own
retention, and never touched this module at all.

Three choices are deliberate:

- **The real wait.** ``ThreadSleeper``, not a no-op: a poll that answers "still
  processing" must actually back off, or the run turns into a tight loop against the
  SAT. The *policy* stays in ``application.policies``; this only supplies the wait.
- **No database.** The downloader's durable output is §6 evidence on disk
  (``source/raw`` and ``source/extracted``), and creating a SQLite database beside an
  accountant's FIEL folders would be a second, unwanted store. The one thing remembered
  between launches is the id of a SAT request that was submitted and never resolved, in a
  hidden JSON file in the client's folder, so the next attempt for the same query keeps
  polling it instead of sending a duplicate. Package downloads are not resumed.
- **The password is resolved, never assumed.** A session cannot exist before
  ``ClientFielResolver`` has proven the certificate, its window, the pair's RFC and the
  password — and a failure there is a ``SetupError`` that names what to fix (§7).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import timedelta
from importlib import metadata
from pathlib import Path

from satcfdi.pacs.sat import Environment  # type: ignore[import-untyped]

from sat_descarga_masiva.application.policies.backoff import ExponentialBackoff, PollingPolicy
from sat_descarga_masiva.application.policies.extraction import ExtractionPolicy
from sat_descarga_masiva.application.ports.gateways import SatGateway
from sat_descarga_masiva.application.ports.progress import ProgressReporter
from sat_descarga_masiva.application.ports.services import Clock, CredentialVault, Sleeper
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.application.use_cases.execute_download import ExecuteDownloadUseCase
from sat_descarga_masiva.application.use_cases.ingest_downloaded_package import (
    IngestDownloadedPackageUseCase,
)
from sat_descarga_masiva.application.use_cases.recover_credentials import (
    CredentialRecovery,
    RecoverCredentialsUseCase,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.facade.client import SatDownloadClient, VersionInfo
from sat_descarga_masiva.infrastructure.client_layout import (
    client_paths,
    known_clients,
    resolve_client,
    resolve_fiel_pair,
)
from sat_descarga_masiva.infrastructure.credentials.client_fiel import (
    ClientFielResolver,
    as_utc,
    ensure_in_force,
    matched_rfc,
)
from sat_descarga_masiva.infrastructure.credentials.fiel import (
    CryptographyFielLoader,
    read_certificate,
)
from sat_descarga_masiva.infrastructure.credentials.installation import (
    FilesystemCredentialStore,
)
from sat_descarga_masiva.infrastructure.credentials.vault import (
    InMemoryCredentialVault,
    KeyringCredentialVault,
)
from sat_descarga_masiva.infrastructure.persistence.memory import InMemoryRequestRepository
from sat_descarga_masiva.infrastructure.persistence.pending_requests import (
    FilePendingRequestLedger,
)
from sat_descarga_masiva.infrastructure.runtime import SystemClock, ThreadSleeper
from sat_descarga_masiva.infrastructure.sat.extract.extractor import SafeZipExtractor
from sat_descarga_masiva.infrastructure.sat.session import open_sat_session
from sat_descarga_masiva.infrastructure.source.filesystem_sink import (
    FilesystemSourceArtifactSink,
)

__all__ = [
    "ENVIRONMENTS",
    "SATCFDI_UNKNOWN_VERSION",
    "build_desktop_client",
    "build_downloader",
    "identity_folder",
    "certificate_ready",
    "installed_versions",
    "known_taxpayers",
    "recover_pending_credentials",
    "source_folder",
]

#: Where an interrupted installation is reported. The message names the taxpayer and the action
#: (never a file's contents, never a password): a window has no console, so the line a person can
#: act on goes to the log the installation's own diagnostics use.
_LOGGER = logging.getLogger(__name__)

ENVIRONMENTS: dict[str, Environment] = {
    "produccion": Environment.PRODUCTION,
    "pruebas": Environment.TEST,
}
"""The argv word → satcfdi environment map: the only place the two vocabularies meet."""

SATCFDI_UNKNOWN_VERSION = "desconocida"
"""Stamped into a manifest when the installed distribution reports no version.

A manifest must state a fact, not a guess: ``"desconocida"`` says the version could
not be read, which is honest, where a hardcoded number would be a second source of
truth that silently rots.
"""

_EXTRACTION_POLICY = ExtractionPolicy(max_total_bytes=64 * 1024 * 1024, max_entries=1_000)
"""The §6a bounds the desktop flow uses — one package's worth, not a disk's."""

_POLLING_POLICY = PollingPolicy(
    initial_delay=timedelta(seconds=1),
    max_delay=timedelta(seconds=4),
    timeout=timedelta(hours=1),
)
"""The same three numbers as ``build_screen_provider``: one policy, one behaviour."""


def build_downloader(  # noqa: PLR0913 (each argument selects one boundary or input)
    *,
    data_root: Path,
    taxpayer: str,
    password: str,
    environment: str,
    progress: ProgressReporter,
    application_version: str,
    gateway: SatGateway | None = None,
    clock: Clock | None = None,
    sleeper: Sleeper | None = None,
    satcfdi_version: str | None = None,
) -> SatDownloadClient:
    """Wire the real engine for one taxpayer and return the facade over it.

    ``gateway``, ``clock``, ``sleeper`` and ``satcfdi_version`` are the seams a test
    overrides; production passes none of them. A replacement ``gateway`` is what makes
    the wiring testable without a FIEL or a network, and it is the same override
    ``build_screen_provider`` offers for the same reason.

    ``application_version`` is required rather than read here: this module is
    composition, not presentation, so the installed-version lookup stays in
    ``cli.version`` and a caller cannot silently get a different string than the one
    ``--version`` prints.

    The password arrives from the caller (a ``.clave.txt`` or a prompt); the window's own
    entry point is :func:`build_desktop_client`, which reads the keyring instead.
    """
    vault = InMemoryCredentialVault()
    vault.save(Rfc(taxpayer), password)
    return _wired(
        data_root=data_root,
        taxpayer=taxpayer,
        vault=vault,
        environment=environment,
        progress=progress,
        application_version=application_version,
        gateway=gateway,
        clock=clock,
        sleeper=sleeper,
        satcfdi_version=satcfdi_version,
    )


def build_desktop_client(  # noqa: PLR0913 (each argument selects one boundary or input)
    *,
    data_root: Path,
    taxpayer: str,
    environment: str,
    clock: Clock,
    progress: ProgressReporter,
    application_version: str,
    vault: CredentialVault | None = None,
    sleeper: Sleeper | None = None,
    gateway: SatGateway | None = None,
    satcfdi_version: str | None = None,
) -> SatDownloadClient:
    """Wire the engine for **one desktop run**: one FIEL read, one session, one facade.

    The difference from :func:`build_downloader` is only where the password comes from and
    where the clock comes from: the window has no terminal to prompt on, so the password is
    the client's own entry in the OS keyring, and the engine's clock is the composition
    root's ``SystemClock`` rather than a default made here.

    ``sleeper``/``gateway`` exist for tests; production passes neither and gets
    ``ThreadSleeper`` over a live :class:`SatcfdiGateway` session. Everything below that —
    the use case, the ingester, the manifest and the poll policy — is the *same*
    construction the standalone downloader uses, because both go through :func:`_wired`.
    """
    return _wired(
        data_root=data_root,
        taxpayer=taxpayer,
        vault=vault if vault is not None else KeyringCredentialVault(),
        environment=environment,
        progress=progress,
        application_version=application_version,
        gateway=gateway,
        clock=clock,
        sleeper=sleeper,
        satcfdi_version=satcfdi_version,
    )


def recover_pending_credentials(
    *, data_root: Path, taxpayers: Sequence[str], vault: CredentialVault | None
) -> tuple[CredentialRecovery, ...]:
    """Settle any FIEL installation this process never finished (§7, §7a).

    Called **before** anything resolves a FIEL or answers a readiness question, because both of
    those read the very files an interrupted installation may have left half-swapped. The
    decision belongs to one use case (``RecoverCredentialsUseCase``); this function is only the
    wiring: the filesystem store, the keyring that holds the password the transaction was about
    to store, and the loader that answers "does this pair open with it?".

    ``vault=None`` is a launch with no secure store to consult (a demo, a test): there is
    nothing to recover *with*, and a scripted launch has no journal either — so it is a no-op
    rather than an error.

    A problem settles nothing and raises: a run must not start on a mixed identity, and the
    refusal names what to fix (``credentials_recovery_unavailable`` for an unreadable record,
    ``vault_unavailable`` for a store that cannot be reached).
    """
    if vault is None:
        return ()
    recover = RecoverCredentialsUseCase(
        store=FilesystemCredentialStore(), vault=vault, loader=CryptographyFielLoader()
    )
    outcomes: list[CredentialRecovery] = []
    for taxpayer in taxpayers:
        try:
            outcome = recover.recover(data_root=data_root, client_rfc=Rfc(taxpayer))
        except ValueError as error:  # not an RFC-shaped folder: not a taxpayer to recover
            raise SetupError(
                f"no se pudo recuperar la instalación de {taxpayer!r}",
                problem=SetupProblem.CLIENT_NOT_FOUND,
                detail="carpeta: no es un RFC",
            ) from error
        if outcome.action != "none":
            _LOGGER.warning(
                "instalación de credenciales interrumpida para %s: %s%s",
                outcome.client_rfc.value,
                outcome.action,
                "" if outcome.clean else " (limpieza pendiente)",
            )
        outcomes.append(outcome)
    unsettled = [outcome for outcome in outcomes if not outcome.settled]
    if unsettled:
        # The store could not be read, so the transaction is exactly as it was: refuse, rather
        # than let a run resolve a FIEL on top of a pair that may still be the wrong one. The
        # next start retries — nothing here has to be undone for that to work.
        raise SetupError(
            "no se pudo recuperar una instalación de credenciales sin el llavero del sistema",
            problem=SetupProblem.CREDENTIALS_RECOVERY_UNAVAILABLE,
            detail=f"llavero: {unsettled[0].detail or SetupProblem.VAULT_UNAVAILABLE.value}",
        )
    return tuple(outcomes)


def _wired(  # noqa: PLR0913 (each argument selects one boundary or input)
    *,
    data_root: Path,
    taxpayer: str,
    vault: CredentialVault,
    environment: str,
    progress: ProgressReporter,
    application_version: str,
    gateway: SatGateway | None,
    clock: Clock | None,
    sleeper: Sleeper | None,
    satcfdi_version: str | None,
) -> SatDownloadClient:
    """The one production graph every download path is built from (§6, §7).

    Both entry points above are argument plumbing around this body, so the CLI and the
    window cannot drift into two different downloads. The order is the readiness order:
    the client folder, the FIEL pair, the certificate's own RFC and window, the password,
    and only then a session (§7).
    """
    engine_clock = clock or SystemClock()
    # An unknown environment is a caller defect, so it is refused before anything on disk
    # is read — no client folder is opened for a run that could never be wired.
    sat_environment = _environment(environment)
    # Settle an installation a killed process left half-done *before* the FIEL is read: the
    # pair and the password must agree before this run decides what they are (§7). A
    # transaction that cannot be settled refuses the run, because downloading on a mixed
    # identity is exactly the failure this recovery exists to prevent.
    recover_pending_credentials(data_root=data_root, taxpayers=(taxpayer,), vault=vault)
    # Resolves the client folder, the FIEL pair, the certificate's own RFC and window,
    # and the password — in that order — before any session exists (§7).
    paths = resolve_client(data_root, taxpayer)
    material = ClientFielResolver(
        data_root=data_root,
        vault=vault,
        loader=CryptographyFielLoader(),
        clock=engine_clock,
    ).resolve_material(taxpayer)
    if gateway is None:
        session = open_sat_session(
            material=material,
            environment=sat_environment,
            clock=engine_clock,
        )
        sat: SatGateway = session.gateway
        identity = session.identity
    else:
        # A caller that injects a gateway has already decided the SAT boundary, so no
        # live session is opened at all — which is what lets the wiring be exercised
        # without a FIEL or a network.
        sat = gateway
        identity = material.identity
    executor = ExecuteDownloadUseCase(
        identity=identity,
        auth=sat,
        requests_gw=sat,
        verifier=sat,
        downloader=sat,
        repository=InMemoryRequestRepository(),
        clock=engine_clock,
        backoff=ExponentialBackoff(_POLLING_POLICY),
        polling=_POLLING_POLICY,
        sleeper=sleeper or ThreadSleeper(),
        progress=progress,
        # Hidden, so it is never mistaken for a document or a credential in the client folder.
        pending=FilePendingRequestLedger(paths.root / ".solicitudes-pendientes.json"),
    )
    ingester = IngestDownloadedPackageUseCase(
        sink=FilesystemSourceArtifactSink(paths.source),
        extractor=SafeZipExtractor(paths.source, _EXTRACTION_POLICY),
    )
    return SatDownloadClient(
        executor=executor,
        ingester=ingester,
        clock=engine_clock,
        versions=VersionInfo(
            satcfdi_version=satcfdi_version or _installed_satcfdi_version(),
            application_version=application_version,
        ),
        policy_version=1,
        progress=progress,
    )


def installed_versions(*, application_version: str) -> VersionInfo:
    """The versions a manifest must state, read from what is actually installed (§6, §7).

    ``application_version`` is passed in for the same reason the builders take it: the
    surface that prints ``--version`` owns that string, and a composition root that guessed
    it would be the second source of truth a manifest must never have.
    """
    return VersionInfo(
        satcfdi_version=_installed_satcfdi_version(),
        application_version=application_version,
    )


def _environment(name: str) -> Environment:
    """Map the argv word to its environment; an unknown word is a caller defect."""
    try:
        return ENVIRONMENTS[name]
    except KeyError:
        raise ValueError(f"unknown SAT environment: {name!r}") from None


def _installed_satcfdi_version() -> str:
    """The adapter version this binary actually carries, as the manifest states it."""
    try:
        return metadata.version("satcfdi")
    except metadata.PackageNotFoundError:
        return SATCFDI_UNKNOWN_VERSION


def certificate_ready(*, data_root: Path, taxpayer: str, clock: Clock | None = None) -> bool:
    """**Certificate** readiness: the pair is present, is this client's, and is in force (§7).

    Deliberately *not* called "credential readiness", because it answers three of §7's five
    questions and says so: the ``.cer`` and its matching ``.key`` are both there (matched by
    stem, the way a run resolves them), the certificate declares this client's RFC, and the
    certificate's own window contains ``clock.now()``. All of that is **public data**.

    What it does not answer — and must never be read as answering — is whether the *key*
    opens: that needs the password, so it happens where the password is (``[C]``'s install
    and every run's resolve) and refuses with ``missing_password``/``invalid_password``/
    ``private_key_mismatch``. A ``[V]`` probe that opened a key to draw a checkmark would be a
    login screen pretending to be a status light.
    """
    try:
        paths = resolve_client(data_root, taxpayer)
        cer_path, key_path = resolve_fiel_pair(paths)
        if not key_path.is_file():  # resolve_fiel_pair already requires it; belt and braces
            return False
        facts = read_certificate(cer_path.read_bytes())
        rfc = matched_rfc(paths.root.name, facts)
        ensure_in_force(facts, rfc, now=as_utc((clock or SystemClock()).now()))
    except (SetupError, ValueError, OSError):
        # Every failure answers the same question the same way: not ready. Which *specific*
        # problem it is belongs to the run (or to the install), whose refusal names it (§7a).
        return False
    return True


# --- what the CLI may ask about the installation --------------------------------


def known_taxpayers(data_root: Path) -> tuple[str, ...]:
    """The taxpayer folders under a data root, sorted; ``()`` when there are none.

    A presentation layer must not walk an installation's layout itself — ``cli/`` may
    not import ``infrastructure`` — so it asks the composition root, which asks the one
    module that owns the layout (``infrastructure.client_layout``). The answer is the
    same one the desktop screens use, so the two can never offer different taxpayers.
    """
    return known_clients(data_root)


def identity_folder(data_root: Path, taxpayer: str) -> Path:
    """``<root>/<RFC>/identidad`` — where the FIEL and its ``.clave.txt`` live."""
    return client_paths(data_root, taxpayer).identity


def source_folder(data_root: Path, taxpayer: str) -> Path:
    """``<root>/<RFC>/source`` — where §6 evidence is retained."""
    return client_paths(data_root, taxpayer).source
