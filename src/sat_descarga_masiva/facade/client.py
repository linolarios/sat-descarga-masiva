"""Thin public facade for SAT ingestion (AGENT.md §4 #9). Orchestration only.

The facade is the public seam: it runs the download use case, builds one
Manifest per downloaded package, and hands each to the ingest use case. It
contains NO SAT/accounting/fiscal/persistence/retry logic — those belong to
the application use cases and infrastructure adapters.

Three entry points, and the difference between them is deliberate:

- :meth:`SatDownloadClient.download` — **Download only**. It stores each package
  as immutable evidence and stops. Extraction, classification, parsing and
  accounting belong to Process (§7), which is why this path takes no extractor.
- :meth:`SatDownloadClient.download_and_ingest` — Download **and** ingest, the
  M1 chain the live acceptance test exercises. It answers the extracted XMLs and
  nothing else, which is all M1 needs.
- :meth:`SatDownloadClient.download_and_ingest_run` — the same chain, answering the
  whole :class:`IngestRun`. The standalone downloader reports what it retained
  (packages, XMLs, the canonical outcome), and it must not re-count or re-derive
  either fact, so the full result is the facade's to return, not the CLI's to guess.

All three build their manifests through the same helper, because package provenance is
the one thing that must never be recomputed differently: a partitioned run issues
several SAT requests, so a manifest is stamped with the ``RequestPackages`` batch
that actually produced the package — never with ``outcome.request_id``, which only
names the *last* request executed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sat_descarga_masiva.application.ports.progress import Activity, ProgressReporter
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


@dataclass(frozen=True)
class IngestRun:
    """What a Download+Ingest run produced, in the run's own vocabulary.

    ``artifacts`` holds one manifest per package the ingester accepted — the same
    manifest the sink stored — and ``extracted`` is the flattened XML list the
    ingester returned, in SAT request order. Nothing here is recomputed: a caller
    that wants counts reads them off these tuples instead of scanning the source
    folder, which would race with its own writes and count somebody else's run.
    """

    outcome: DownloadOutcome
    artifacts: tuple[Manifest, ...]
    extracted: tuple[ExtractedXml, ...]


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
        progress: ProgressReporter | None = None,
    ) -> None:
        self._executor = executor
        self._ingester = ingester
        self._clock = clock
        self._versions = versions
        self._policy_version = policy_version
        self._sink = sink
        #: Optional because the M1 client predates the desktop loop. When present, the
        #: facade announces the one phase it genuinely owns: storing and extracting a
        #: package's evidence. That is a real event, not a timer.
        self._progress = progress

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
        """Download and ingest, answering where the run got to.

        Kept as the M1 signature; :meth:`download_and_ingest_run` is the same run
        with its evidence attached, so the two can never disagree.
        """
        return self.download_and_ingest_run(query).extracted

    def download_and_ingest_run(self, query: DownloadQuery) -> IngestRun:
        """Download, persist, extract — and answer the outcome plus what it retained."""
        outcome = self._executor.execute(query)
        artifacts: list[Manifest] = []
        results: list[ExtractedXml] = []
        for batch in outcome.batches:
            for package in batch.packages:
                self._announce_ingestion()
                manifest = self._manifest(query, package, batch.request_id)
                results.extend(self._ingester.ingest(package, manifest))
                artifacts.append(manifest)
        return IngestRun(outcome=outcome, artifacts=tuple(artifacts), extracted=tuple(results))

    def _announce_ingestion(self) -> None:
        """Tell a listening surface that a package is being stored and extracted.

        A passive observation: the facade never branches on it, and a reporter that
        raises is a reporter defect (``ProgressReporter`` forbids raising). Announcing
        before the work is honest — it names the phase the run is entering.
        """
        if self._progress is not None:
            self._progress.waiting(Activity.INGESTING)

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
