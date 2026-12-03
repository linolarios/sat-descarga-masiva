"""`FilesystemOutputSink` — one named report file, written atomically.

The name is the contract and the directory is the caller's (§11 M4's ``/output/<Cliente>_…``),
so the sink refuses anything that is not a bare file name: a path, a traversal or an absolute
location is a caller error, and a report generator must not be able to choose where a file
lands on this machine.

A write is atomic — a temporary file in the same directory, then ``os.replace`` — so a reader
never opens half a workbook and a failed write leaves the previous report intact.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["FilesystemOutputSink"]

#: A name is one path component: no separators, no traversal, not absolute.
_REFUSED = ("/", "\\", "..")


class FilesystemOutputSink:
    """Implements `application.ports.output.OutputSink` over a directory."""

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root)

    @property
    def root(self) -> Path:
        """The directory this sink writes into — the caller's own choice, never a default."""
        return self._root

    def store(self, name: str, content: bytes) -> str:
        """Write ``content`` under ``name``, atomically, and answer the stored name."""
        _refuse_unsafe(name)
        self._root.mkdir(parents=True, exist_ok=True)
        target = self._root / name
        temporary = self._root / f".{name}.tmp"
        temporary.write_bytes(content)
        os.replace(temporary, target)
        return name


def _refuse_unsafe(name: str) -> None:
    """Reject a name that could escape the directory, before anything is written."""
    if not name.strip():
        raise ValueError("a report needs a name")
    if Path(name).name != name or any(part in name for part in _REFUSED):
        raise ValueError(
            f"{name!r} is not a bare file name: the report's own name is the contract and the"
            " directory belongs to the caller"
        )
