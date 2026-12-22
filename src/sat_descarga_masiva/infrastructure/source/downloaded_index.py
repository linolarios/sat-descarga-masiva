"""DownloadedQueryIndex — read-only answer to "was this exact query already downloaded?".

The raw store keeps one ``<sha256>.manifest.json`` beside each ``<sha256>.zip`` and the
manifest records the full query that produced the package. That evidence lives in the
client's folder, not in the database, so it survives a database reset and is the one
place that can say a period is already on disk without asking SAT (which limits how many
times an identical request may be sent: 5002 / 5005).

Everything here is conservative: a query counts as downloaded only when a readable
manifest records an *equal* query **and** its ``.zip`` is still present. A damaged,
unreadable or orphaned sidecar reads as "not downloaded", so the worst outcome of a bad
file is one extra SAT request, never a silently skipped period.

A range SAT made the client split (5003) is stored as its halves, so no single manifest
records the whole month. ``record`` therefore leaves a *completion marker* in
``source/completed/``: the whole query plus the digests of the packages that satisfied it.
The marker counts only while every one of those packages is still present.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.infrastructure.source.codec import (
    manifest_from_dict,
    query_from_dict,
    query_to_dict,
)


class DownloadedQueryIndex:
    """Implements ``application.ports.source.DownloadedQueries`` over ``source/``."""

    def __init__(self, source_root: Path) -> None:
        self._raw = source_root / "raw"
        self._completed = source_root / "completed"

    def has(self, query: DownloadQuery) -> bool:
        return self._marked(query) or self._manifested(query)

    def record(self, query: DownloadQuery, package_hashes: Iterable[str]) -> None:
        """Remember that ``query`` as a whole was satisfied by these packages.

        Never raises: a marker that cannot be written only means the period is asked again.
        """
        hashes = sorted(set(package_hashes))
        if not hashes:
            return
        payload = {"query": query_to_dict(query), "packages": hashes}
        try:
            self._completed.mkdir(parents=True, exist_ok=True)
            self._atomic_write(
                self._marker_path(query), json.dumps(payload, indent=2).encode("utf-8")
            )
        except OSError:
            return

    def _marker_path(self, query: DownloadQuery) -> Path:
        key = json.dumps(query_to_dict(query), sort_keys=True).encode("utf-8")
        return self._completed / f"{hashlib.sha256(key).hexdigest()}.json"

    def _marked(self, query: DownloadQuery) -> bool:
        try:
            payload: Any = json.loads(self._marker_path(query).read_text(encoding="utf-8"))
            recorded = query_from_dict(payload["query"])
            hashes = payload["packages"]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if recorded != query or not isinstance(hashes, list) or not hashes:
            return False
        return all(isinstance(sha, str) and (self._raw / f"{sha}.zip").is_file() for sha in hashes)

    def _manifested(self, query: DownloadQuery) -> bool:
        try:
            sidecars = sorted(self._raw.glob("*.manifest.json"))
        except OSError:
            return False
        return any(self._records(sidecar, query) for sidecar in sidecars)

    def _records(self, sidecar: Path, query: DownloadQuery) -> bool:
        try:
            manifest = manifest_from_dict(json.loads(sidecar.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if manifest.query != query:
            return False
        return (self._raw / f"{manifest.sha256}.zip").is_file()

    def _atomic_write(self, path: Path, data: bytes) -> None:
        handle, temporary = tempfile.mkstemp(dir=self._completed, prefix=".marker.", suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
