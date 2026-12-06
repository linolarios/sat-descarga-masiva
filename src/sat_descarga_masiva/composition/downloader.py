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
- **No durable state.** ``InMemoryRequestRepository`` keeps request ids for the
  length of the process. The downloader's durable output is §6 evidence on disk
  (``source/raw`` and ``source/extracted``), and creating a SQLite database beside an
  accountant's FIEL folders would be a second, unwanted store. **A window therefore does
  not resume an interrupted run**; that capability is not claimed by either surface.
- **The password is resolved, never assumed.** A session cannot exist before
  ``ClientFielResolver`` has proven the certificate, its window, the pair's RFC and the
  password — and a failure there is a ``SetupError`` that names what to fix (§7).
"""

from __future__ import annotations

from datetime import timedelta
from importlib import metadata
from pathlib import Path

from satcfdi.pacs.sat import Environment  # type: ignore[import-untyped]

from sat_descarga_masiva.application.policies.backoff import ExponentialBackoff, PollingPolicy
from sat_descarga_masiva.application.policies.extraction import ExtractionPolicy
from sat_descarga_masiva.application.ports.gateways import SatGateway
from sat_descarga_masiva.application.ports.progress import ProgressReporter
from sat_descarga_masiva.application.ports.services import Clock, CredentialVault, Sleeper
from sat_descarga_masiva.application.setup import SetupError
from sat_descarga_masiva.application.use_cases.execute_download import ExecuteDownloadUseCase
from sat_descarga_masiva.application.use_cases.ingest_downloaded_package import (
    IngestDownloadedPackageUseCase,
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
from sat_descarga_masiva.infrastructure.credentials.vault import (
    InMemoryCredentialVault,
    KeyringCredentialVault,
)
from sat_descarga_masiva.infrastructure.persistence.memory import InMemoryRequestRepository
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
    "identity_ready",
    "installed_versions",
    "known_taxpayers",
    "source_folder",
]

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


def identity_ready(*, data_root: Path, taxpayer: str, clock: Clock | None = None) -> bool:
    """Is this client's FIEL present, their own, and inside its validity window (§7)?

    The readiness question a screen may ask **without spending a secret**: the certificate
    is public data and its window is a fact, while the password and the private key stay
    unread — a ``[V]`` probe that opened a key to answer a boolean would be reading a
    secret to draw a checkmark. Whether the key *opens* is the run's own question, and it
    refuses with ``missing_password``/``invalid_password`` before any request (§7a).
    """
    try:
        paths = resolve_client(data_root, taxpayer)
        cer_path, _key_path = resolve_fiel_pair(paths)
        facts = read_certificate(cer_path.read_bytes())
        rfc = matched_rfc(paths.root.name, facts)
        ensure_in_force(facts, rfc, now=as_utc((clock or SystemClock()).now()))
    except (SetupError, ValueError, OSError):
        # Every failure answers the same question the same way: not ready. Which *specific*
        # problem it is belongs to the run, whose refusal names it (§7a).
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
