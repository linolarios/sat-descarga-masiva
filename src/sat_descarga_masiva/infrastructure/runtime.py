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

import time
from datetime import UTC, datetime, timedelta


class SystemClock:
    """Implements application.ports.services.Clock over the system clock."""

    def now(self) -> datetime:
        """An aware UTC instant, so no later reader has to guess the zone."""
        return datetime.now(UTC)


class ThreadSleeper:
    """Implements application.ports.services.Sleeper by blocking this thread."""

    def sleep(self, delay: timedelta) -> None:
        """Block for exactly ``delay`` — the caller owns whether waiting is right."""
        time.sleep(delay.total_seconds())
