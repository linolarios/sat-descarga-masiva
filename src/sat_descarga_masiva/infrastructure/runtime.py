"""The process's own time and waiting — thin adapters over the application ports (§3).

`Clock` and `Sleeper` were protocols with no production implementation, so the graph
could not be assembled outside a test. These are deliberately the smallest possible
bodies: the *policy* (how long to wait, how many times) lives in
`application.policies`, and deciding anything here would give the engine a second
opinion about retries.

`SystemClock` is the **engine's** clock. It is not `cli.clock.local_now`: that one
stamps a screen header and must never reach a retry, a quota wait or a persisted
timestamp (§7b).
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

from sat_descarga_masiva.domain.errors import OperationCancelledError


class SystemClock:
    """Implements application.ports.services.Clock over the system clock."""

    def now(self) -> datetime:
        """An aware UTC instant, so no later reader has to guess the zone."""
        return datetime.now(UTC)


class ThreadSleeper:
    """Implements application.ports.services.Sleeper by blocking this thread.

    ``stop`` is the launch's "closing" signal. A wait cut short by it raises
    ``OperationCancelledError`` instead of returning, so a worker polling SAT for up to an
    hour ends when the window closes rather than keeping the process alive.
    """

    def __init__(self, stop: threading.Event | None = None) -> None:
        self._stop = stop

    def sleep(self, delay: timedelta) -> None:
        """Block for exactly ``delay`` — the caller owns whether waiting is right."""
        if self._stop is None:
            time.sleep(delay.total_seconds())
        elif self._stop.wait(delay.total_seconds()):
            raise OperationCancelledError("the launch is closing")
