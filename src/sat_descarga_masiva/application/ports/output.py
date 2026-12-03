"""Where a generated report lands: one named artifact, written once (§11 M4/M5).

The name is the contract (`<Cliente>_<AAAAMM>.xlsx`, `<Cliente>_DIOT_<AAAAMM>.txt`) and the
sink owns the directory: a report generator that decided where a file lives would be choosing
a host path, which is configuration's business and never a projection's.
"""

from __future__ import annotations

from typing import Protocol

__all__ = ["OutputSink"]


class OutputSink(Protocol):
    """Store bytes under a relative name, and answer the name it stored.

    ``ValueError`` is the whole refusal vocabulary: a name that is not a bare file name (a
    path, a traversal, an absolute location) is a caller error, not an operational failure.
    """

    def store(self, name: str, content: bytes) -> str: ...
