"""Composition root for the standalone downloader (`SAT-Descargar`).

This is the one module in the downloader's path that may name ``satcfdi``: ``cli/``
may not, and the engine must not, so the SAT environment a word in argv selects has
to be turned into a real :class:`satcfdi.pacs.sat.Environment` *here*. Everything
else is the production graph, assembled exactly the way the desktop provider
assembles it — same policies, same adapters, same manifest builder (the facade), so a
frozen CLI and a future live screen cannot drift into two different downloads.

Three choices are deliberate:

- **The real wait.** ``ThreadSleeper``, not a no-op: a poll that answers "still
  processing" must actually back off, or the run turns into a tight loop against the
  SAT. The *policy* stays in ``application.policies``; this only supplies the wait.
- **No durable state.** ``InMemoryRequestRepository`` keeps request ids for the
  length of the process. The downloader's durable output is §6 evidence on disk
  (``source/raw`` and ``source/extracted``), and creating a SQLite database beside an
  accountant's FIEL folders would be a second, unwanted store.
- **The password arrives, it is not fetched.** ``cli/`` obtains it (a file or a
  prompt) and hands it in; a session still cannot exist before
  ``ClientFielResolver`` has proven the certificate, its window and the password.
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
from sat_descarga_masiva.application.ports.services import Clock, Sleeper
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
)
from sat_descarga_masiva.infrastructure.credentials.client_fiel import ClientFielResolver
from sat_descarga_masiva.infrastructure.credentials.fiel import CryptographyFielLoader
from sat_descarga_masiva.infrastructure.credentials.vault import InMemoryCredentialVault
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
    "build_downloader",
    "identity_folder",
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
    """
    engine_clock = clock or SystemClock()
    # An unknown environment is a caller defect, so it is refused before anything on disk
    # is read — no client folder is opened for a run that could never be wired.
    sat_environment = _environment(environment)
    # Resolves the client folder, the FIEL pair, the certificate's own RFC and window,
    # and the password — in that order — before any session exists (§7).
    paths = resolve_client(data_root, taxpayer)
    vault = InMemoryCredentialVault()
    vault.save(Rfc(taxpayer), password)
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
