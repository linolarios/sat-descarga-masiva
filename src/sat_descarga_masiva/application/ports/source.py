"""Ports for the immutable source-artifact store and safe package extraction (§6, §6a)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from sat_descarga_masiva.domain.model.manifest import Manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.source import ExtractedXml
from sat_descarga_masiva.domain.model.value_objects import PackageId


class DownloadedQueries(Protocol):
    """Read-only: is this exact query already retained on disk?

    ``True`` only when the evidence is intact (manifest readable, query equal, artifact
    present). Anything doubtful answers ``False``, so the cost of a bad file is one more SAT
    request, never a skipped period.

    ``record`` remembers that a query *as a whole* was satisfied by the given package digests.
    A month SAT made the client split is stored as halves, so only this record can say the
    month is complete. It never raises: a record that cannot be kept just means a repeat request.
    """

    def has(self, query: DownloadQuery) -> bool: ...

    def record(self, query: DownloadQuery, package_hashes: Iterable[str]) -> None: ...


class SourceArtifactSink(Protocol):
    """Append-only immutable raw store: writes source/raw/<sha256>.zip + manifest sidecar.

    ``store`` verifies the bytes against ``manifest.sha256`` **before** writing anything and
    refuses a package that disagrees with a ``SourceIntegrityError`` (§6a.2). That refusal is
    an expected operational failure, not a defect: the package is not the evidence the manifest
    describes, so the artifact is rejected and the run fails at ingestion.
    """

    def store(self, manifest: Manifest, content: bytes) -> None: ...


class PackageExtractor(Protocol):
    """Safe, bound, re-runnable extraction of a downloaded package (AGENT.md §6a #4)."""

    def extract(self, package_id: PackageId, content: bytes) -> tuple[ExtractedXml, ...]: ...


class ExtractedXmlReader(Protocol):
    """Re-read the EXACT bytes of one extracted XML artifact (M2.8, §6a.2).

    Addressed by the artifact's own identity (``tipo`` + ``uuid``) — never by
    scanning a directory — and the bytes must still hash to the recorded
    ``sha256`` before any consumer sees them, so a file that changed underneath us
    (or a path smuggled out of the extraction root) fails with ``ExtractionError``
    instead of silently feeding a parse.
    """

    def read(self, artifact: ExtractedXml) -> bytes: ...
