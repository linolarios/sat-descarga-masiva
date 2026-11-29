"""The non-animated rendering path of §7b, as a ``ProgressReporter``.

``NullProgressReporter`` means *reporting is disabled*; this reporter means
*reporting is enabled and drawn as stable lines* — the path §7b requires for
non-TTY output, CI, redirected logs and ``--no-animation``. The distinction matters:
a redirected log still gets progress, it just never gets motion.

It is the only module in `cli/` that performs I/O, and therefore the only place the
port's *Must not raise* obligation can honestly be discharged. The engine keeps no
defensive handler on purpose (a broken adapter is a defect in the adapter, not an
outcome of the run), so a stream that is closed, full or gone is absorbed here —
while a defect in this module's own formatting still surfaces as a bug. That is why
the catch is two specific exceptions and not a blanket one.
"""

from __future__ import annotations

from typing import TextIO

from sat_descarga_masiva.application.ports.progress import Activity, UnitProgress
from sat_descarga_masiva.cli.render import activity_line, progress_line

__all__ = ["StaticProgressReporter"]

_STREAM_FAILURES = (OSError, ValueError)
"""A write can fail for the device (:class:`OSError`) or because the handle is closed
(:class:`ValueError`); nothing else belongs to the stream."""


class StaticProgressReporter:
    """Writes one stable line per signal, flushing each, to a stream it does not own.

    No deduplication, no buffering and no counters: what the use case reported is what
    the log records, in order. The caller supplies the stream — nothing here reaches
    for the process's stdout, so redirection works without a global.
    """

    def __init__(self, stream: TextIO, *, unit_label: str = "paquetes") -> None:
        self._stream = stream
        self._unit_label = unit_label

    def waiting(self, activity: Activity) -> None:
        """Report unmeasurable work in progress. Must not raise."""
        self._write(activity_line(activity))

    def units_completed(self, progress: UnitProgress) -> None:
        """Report determinate progress against a real total. Must not raise."""
        self._write(progress_line(progress, unit_label=self._unit_label))

    def _write(self, line: str) -> None:
        """Write and flush one line, absorbing only stream failures."""
        try:
            self._stream.write(f"{line}\n")
            self._stream.flush()
        except _STREAM_FAILURES:
            return
