"""``PendingRequestLedger`` over one small JSON file inside a client's folder.

It stores only what is needed to resume: the query's identity and the SAT's request id,
both public. No credential, token or document content ever reaches this file. A file that
is missing, unreadable or malformed reads as "nothing pending", because resuming is an
optimisation: the worst outcome of losing the file is one fresh request, which is what the
application did before this ledger existed.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.value_objects import RequestId


def query_key(query: DownloadQuery) -> str:
    """The identity of a query: two queries share a SAT request only when every part matches."""
    parts = (
        query.service.value,
        query.direction.value,
        query.request_type.value,
        query.date_range.start.isoformat(),
        query.date_range.end.isoformat(),
        query.rfc_solicitante.value,
        query.document_status.value,
        query.rfc_emisor.value if query.rfc_emisor is not None else "",
        query.rfc_receptor.value if query.rfc_receptor is not None else "",
    )
    return "|".join(str(part) for part in parts)


class FilePendingRequestLedger:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def recall(self, query: DownloadQuery) -> RequestId | None:
        with self._lock:
            stored = self._read().get(query_key(query))
        if stored is None:
            return None
        try:
            return RequestId(stored)
        except ValueError:
            return None

    def remember(self, query: DownloadQuery, request_id: RequestId) -> None:
        with self._lock:
            entries = self._read()
            entries[query_key(query)] = request_id.value
            self._write(entries)

    def forget(self, query: DownloadQuery) -> None:
        with self._lock:
            entries = self._read()
            if entries.pop(query_key(query), None) is not None:
                self._write(entries)

    def _read(self) -> dict[str, str]:
        try:
            loaded = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(loaded, dict):
            return {}
        return {k: v for k, v in loaded.items() if isinstance(k, str) and isinstance(v, str)}

    def _write(self, entries: dict[str, str]) -> None:
        # A ledger that cannot be written must not fail the download it only helps resume.
        temporary = self._path.with_name(self._path.name + ".tmp")
        try:
            if entries:
                temporary.write_text(json.dumps(entries, sort_keys=True), encoding="utf-8")
                os.replace(temporary, self._path)
            else:
                self._path.unlink(missing_ok=True)
        except OSError:
            temporary.unlink(missing_ok=True)
