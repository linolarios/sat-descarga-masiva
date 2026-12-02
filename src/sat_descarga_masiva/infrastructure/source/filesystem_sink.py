"""FilesystemSourceArtifactSink — immutable, append-only raw source store.

Layout (per package, in the flat `raw/` dir so many packages coexist):
    source/raw/<sha256>.zip
    source/raw/<sha256>.manifest.json

Immutable by construction: the artifact name is its content hash, so storing the
same package twice is a no-op and we NEVER overwrite an existing artifact — that
would silently replace evidence (AGENT.md §6 / boundary).

Both files are written to a temporary name and moved into place, so a crash leaves
either the previous state or the new one — never a half-written artifact under its
final name. The ZIP is the authoritative half: if the sidecar is missing it is
regenerated from the artifact, and if the artifact no longer hashes to its name the
store fails loudly instead of "repairing" evidence it did not write (§6a.2).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from sat_descarga_masiva.domain.errors import SourceIntegrityError
from sat_descarga_masiva.domain.model.manifest import Manifest
from sat_descarga_masiva.domain.model.source import sha256_hex
from sat_descarga_masiva.infrastructure.source.codec import manifest_from_dict, manifest_to_dict


class FilesystemSourceArtifactSink:
    """Implements application.ports.source.SourceArtifactSink over the filesystem."""

    def __init__(self, root: Path) -> None:
        self._raw = root / "raw"

    def store(self, manifest: Manifest, content: bytes) -> None:
        sha = manifest.sha256
        if sha256_hex(content) != sha:
            # §6a.2, and an *expected* failure: the bytes do not describe the evidence the
            # manifest records, so nothing is written. `SourceIntegrityError` is what makes the
            # orchestrator persist a FAILED run at this stage instead of re-raising a defect.
            raise SourceIntegrityError(
                f"manifest.sha256 records {sha}, the package hashes to {sha256_hex(content)}"
            )
        zip_path = self._raw / f"{sha}.zip"
        manifest_path = self._raw / f"{sha}.manifest.json"
        zip_present = zip_path.exists()
        manifest_present = manifest_path.exists()

        if manifest_present and not zip_present:
            raise SourceIntegrityError(
                f"manifest sidecar exists without its artifact: {manifest_path.name}"
            )
        if zip_present:
            self._verify_artifact(zip_path, sha)
            if manifest_present:
                self._verify_sidecar(manifest_path, sha)
                return  # Complete pair: duplicate artifact, nothing to write.
            # Half-written evidence: the artifact is authoritative, so repair.
        self._raw.mkdir(parents=True, exist_ok=True)
        if not zip_present:
            self._atomic_write(zip_path, content)
        if not manifest_present:
            self._atomic_write(manifest_path, _payload(manifest))

    def _verify_artifact(self, zip_path: Path, sha: str) -> None:
        if sha256_hex(zip_path.read_bytes()) != sha:
            raise SourceIntegrityError(
                f"stored artifact no longer matches its digest: {zip_path.name}"
            )

    def _verify_sidecar(self, manifest_path: Path, sha: str) -> None:
        try:
            recorded = manifest_from_dict(json.loads(manifest_path.read_text(encoding="utf-8")))
        except (ValueError, KeyError, TypeError) as error:
            raise SourceIntegrityError(
                f"unreadable manifest sidecar: {manifest_path.name}"
            ) from error
        if recorded.sha256 != sha:
            raise SourceIntegrityError(
                f"manifest sidecar records another digest: {manifest_path.name}"
            )

    def _atomic_write(self, path: Path, data: bytes) -> None:
        """Write beside the destination, then move it into place atomically."""
        handle, temporary = tempfile.mkstemp(dir=self._raw, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _payload(manifest: Manifest) -> bytes:
    return json.dumps(manifest_to_dict(manifest), indent=2).encode("utf-8")
