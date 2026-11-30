"""Thin public facade for SAT ingestion (AGENT.md §4 #9). Orchestration only.

The facade is the public seam: it runs the download use case, builds one
Manifest per downloaded package, and hands each to the ingest use case. It
contains NO SAT/accounting/fiscal/persistence/retry logic — those belong to
the application use cases and infrastructure adapters.

Two entry points, and the difference between them is deliberate:

- :meth:`SatDownloadClient.download` — **Download only**. It stores each package
  as immutable evidence and stops. Extraction, classification, parsing and
  accounting belong to Process (§7), which is why this path takes no extractor.
- :meth:`SatDownloadClient.download_and_ingest` — Download **and** ingest, the
  M1 chain the live acceptance test exercises.

Both build their manifests through the same helper, because package provenance is
the one thing that must never be recomputed differently: a partitioned run issues
several SAT requests, so a manifest is stamped with the ``RequestPackages`` batch
that actually produced the package — never with ``outcome.request_id``, which only
names the *last* request executed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sat_descarga_masiva.application.ports.services import Clock
from sat_descarga_masiva.application.ports.source import SourceArtifactSink
from sat_descarga_masiva.domain.model.manifest import Manifest, build_manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import DownloadOutcome, Package
from sat_descarga_masiva.domain.model.source import ExtractedXml, sha256_hex
from sat_descarga_masiva.domain.model.value_objects import RequestId


@dataclass(frozen=True)
class VersionInfo:
    """Adaptor/application versions stamped onto each §6 manifest."""

    satcfdi_version: str
    application_version: str


@dataclass(frozen=True)
class DownloadRun:
    """What a Download-only run produced: the canonical outcome and its evidence.

    ``artifacts`` holds exactly the manifests handed to the source sink — one per
    persisted package — so the caller can report what was stored without inventing
    a second evidence vocabulary: ``FilesystemSourceArtifactSink.store`` returns
    nothing, and the ``Manifest`` already carries identity and provenance (§6).
    """

    outcome: DownloadOutcome
    artifacts: tuple[Manifest, ...]


class _Executor(Protocol):
    def execute(self, query: DownloadQuery) -> DownloadOutcome: ...


class _Ingester(Protocol):
    def ingest(self, package: Package, manifest: Manifest) -> tuple[ExtractedXml, ...]: ...


class SatDownloadClient:
    """Chain ExecuteDownloadUseCase -> Manifest build -> (store | ingest)."""

    def __init__(  # noqa: PLR0913 (each collaborator is a real boundary)
        self,
        *,
        executor: _Executor,
        ingester: _Ingester,
        clock: Clock,
        versions: VersionInfo,
        policy_version: int = 1,
        sink: SourceArtifactSink | None = None,
    ) -> None:
        self._executor = executor
        self._ingester = ingester
        self._clock = clock
        self._versions = versions
        self._policy_version = policy_version
        self._sink = sink

    def download(self, query: DownloadQuery) -> DownloadRun:
        """Download, persist the immutable evidence, and stop before extraction (§6, §7).

        The sink is optional in the constructor because the M1 ingest-only client
        predates this path and stays source-compatible; a Download-only run without
        one would silently discard the evidence it just fetched, so it refuses here
        instead of losing it.
        """
        sink = self._sink
        if sink is None:
            raise ValueError("download() requires a source sink to persist package evidence")

        outcome = self._executor.execute(query)
        artifacts: list[Manifest] = []
        # Iterate the batches, never the flattened packages: the batch carries the
        # request that produced these packages, and flattening loses that binding.
        for batch in outcome.batches:
            for package in batch.packages:
                manifest = self._manifest(query, package, batch.request_id)
                sink.store(manifest, package.content)
                artifacts.append(manifest)
        return DownloadRun(outcome=outcome, artifacts=tuple(artifacts))

    def download_and_ingest(self, query: DownloadQuery) -> tuple[ExtractedXml, ...]:
        outcome = self._executor.execute(query)
        results: list[ExtractedXml] = []
        for batch in outcome.batches:
            for package in batch.packages:
                manifest = self._manifest(query, package, batch.request_id)
                results.extend(self._ingester.ingest(package, manifest))
        return tuple(results)

    def _manifest(self, query: DownloadQuery, package: Package, request_id: RequestId) -> Manifest:
        """One §6 manifest, stamped with the SAT request that produced the package."""
        return build_manifest(
            sha256=sha256_hex(package.content),
            client_rfc=query.rfc_solicitante,
            service=query.service,
            direction=query.direction,
            request_id=request_id,
            package_id=package.package_id,
            downloaded_at=self._clock.now(),
            satcfdi_version=self._versions.satcfdi_version,
            application_version=self._versions.application_version,
            query=query,
            policy_version=self._policy_version,
        )
