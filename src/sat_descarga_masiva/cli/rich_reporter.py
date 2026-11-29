"""§7b's animated path: one ``Live`` cell, one owner, one lock.

The reporter is the only thing in the package allowed to animate. It owns exactly
one Rich ``Live`` for its whole run, one reporter-owned lock, and (optionally) one
background refresh thread; it owns nothing else. The engine reads a
:class:`~sat_descarga_masiva.application.ports.progress.ProgressReporter` and never
learns that any of this exists.

**Concurrency model.** All mutable presentation state (``_live``, ``_failure``,
``_closing``, ``_closed``, ``_thread``) is guarded by ``_lock``, which belongs to
this object. Rich's internal lock is never touched: this module only calls public
``Live`` methods, so the only possible nesting is *ours → Rich's*, and Rich never
calls back into this object — there is no cycle to deadlock on.

**Terminal degradation.** The port says a reporter must not raise, so the first
ordinary failure while drawing is absorbed, remembered, and ends animation for the
run. ``BaseException`` is never caught: ``KeyboardInterrupt`` and ``SystemExit``
belong to the user, not to a progress cell. A defect in a *builder* is different —
builders are pure and their exceptions surface when they are tested directly; the
reporter contains the first one it sees because a broken adapter must not become
an outcome of the run.

**Shutdown.** ``close()`` may be called once, twice, or concurrently with a
refresh tick. It never joins while holding the lock and never joins itself, and it
stops the ``Live`` outside the lock, so a stream that is gone cannot block the
critical section. A join that times out is not an error: the stop event is already
set, so the tick returns without touching the cell again.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from types import TracebackType
from typing import Final, Protocol

from rich.console import Console, RenderableType
from rich.live import Live

from sat_descarga_masiva.application.ports.progress import Activity, UnitProgress
from sat_descarga_masiva.cli import screen
from sat_descarga_masiva.cli.theme import Theme

__all__ = ["LockLike", "RichProgressReporter"]


class LockLike(Protocol):
    """The part of a lock this module uses: the ``with`` statement, nothing else."""

    def __enter__(self) -> bool: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...


class RichProgressReporter:
    """Draws in-flight signals into a single live cell, and never raises.

    ``animate=False`` keeps the cell (and the serialization) but starts no refresh
    thread — which is what the tests drive deterministically, and what a caller
    that wants one redraw per signal can ask for.
    """

    __slots__ = (
        "_animate",
        "_closed",
        "_closing",
        "_console",
        "_failure",
        "_interval",
        "_live",
        "_lock",
        "_stop",
        "_theme",
        "_thread",
    )

    _JOIN_SECONDS: Final = 1.0
    """Bounded so a wedged stream cannot hold the process open at exit."""

    def __init__(
        self,
        console: Console,
        *,
        theme: Theme,
        refresh_per_second: int = 8,
        animate: bool = True,
        lock: LockLike | None = None,
    ) -> None:
        if refresh_per_second < 1:
            raise ValueError(f"refresh_per_second must be at least 1: {refresh_per_second}")
        self._console = console
        self._theme = theme
        self._interval = 1 / refresh_per_second
        self._animate = animate
        self._lock: LockLike = lock if lock is not None else threading.RLock()
        self._stop = threading.Event()
        self._live: Live | None = None
        self._thread: threading.Thread | None = None
        self._failure: Exception | None = None
        self._closing = False
        self._closed = False

    # --- observable state ---------------------------------------------------

    @property
    def failure(self) -> Exception | None:
        """The first failure that degraded this reporter, or ``None`` while healthy."""
        with self._lock:
            return self._failure

    @property
    def degraded(self) -> bool:
        """Whether drawing has been given up for the rest of the run."""
        return self.failure is not None

    # --- protocol ----------------------------------------------------------

    def waiting(self, activity: Activity) -> None:
        """Report unmeasurable work in progress. Must not raise."""
        self._present(lambda: screen.activity_renderable(activity, theme=self._theme))

    def units_completed(self, progress: UnitProgress) -> None:
        """Report determinate progress against a real total. Must not raise."""
        self._present(lambda: screen.progress_renderable(progress, theme=self._theme))

    # --- lifecycle ---------------------------------------------------------

    def __enter__(self) -> RichProgressReporter:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the cell and let the exception — including ``KeyboardInterrupt`` — go."""
        self.close()

    def close(self) -> None:
        """Stop the monitor and the cell, at most once, without blocking on a live tick."""
        with self._lock:
            if self._closed:
                return
            self._closing = True
            self._stop.set()
            thread, self._thread = self._thread, None

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=self._JOIN_SECONDS)

        with self._lock:
            live, self._live = self._live, None
            self._closed = True

        if live is not None:
            self._stop_live(live)

    # --- internals ---------------------------------------------------------

    def _present(self, build: Callable[[], RenderableType]) -> None:
        """Build, draw and redraw as one serialized step; absorb the first failure.

        The builder runs inside the lock on purpose: it is pure and fast, and doing
        so leaves no window between "the fact was accepted" and "the cell shows
        it". Nothing here re-raises an ordinary exception — that is the port's
        contract — while ``BaseException`` passes straight through.
        """
        doomed: Live | None = None
        with self._lock:
            if self._settled_locked():
                return
            try:
                live = self._ensure_live_locked()
                live.update(build(), refresh=False)
                live.refresh()
            except Exception as error:  # noqa: BLE001 - the port forbids raising
                doomed = self._degrade_locked(error)
        if doomed is not None:
            self._stop_live(doomed)

    def _refresh_once(self) -> None:
        """One refresh tick, under the same lock the public verbs take."""
        doomed: Live | None = None
        with self._lock:
            live = self._live
            if self._settled_locked() or live is None:
                return
            try:
                live.refresh()
            except Exception as error:  # noqa: BLE001 - the port forbids raising
                doomed = self._degrade_locked(error)
        if doomed is not None:
            self._stop_live(doomed)

    def _run_refresh(self) -> None:
        """The monitor: wait for the interval, tick, repeat until stopped."""
        while not self._stop.wait(self._interval):
            self._refresh_once()

    def _ensure_live_locked(self) -> Live:
        """The one cell, created and started on first use. Requires the lock."""
        live = self._live
        if live is None:
            live = Live(
                screen.placeholder(),
                console=self._console,
                auto_refresh=False,
                screen=False,
                transient=True,
                redirect_stdout=False,
                redirect_stderr=False,
            )
            live.start(refresh=False)
            self._live = live
            self._start_monitor_locked()
        return live

    def _start_monitor_locked(self) -> None:
        """Start the refresh monitor once, if this reporter is allowed to animate."""
        if not self._animate or self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run_refresh, name="cli-progress-refresh", daemon=True
        )
        self._thread.start()

    def _settled_locked(self) -> bool:
        """Whether drawing is over for this run: degraded, closing or closed."""
        return self._failure is not None or self._closing or self._closed

    def _degrade_locked(self, error: Exception) -> Live | None:
        """Remember the first failure, end animation, hand the cell back. Requires the lock.

        Never joins and never stops anything itself: a degrade happens on whichever
        thread saw the failure — possibly the monitor's own — and a thread cannot
        join itself. The caller stops the returned cell after releasing the lock.
        """
        if self._failure is None:
            self._failure = error
        self._stop.set()
        live, self._live = self._live, None
        return live

    def _stop_live(self, live: Live) -> None:
        """Stop a detached cell, absorbing a stream that is already gone."""
        try:
            live.stop()
        except Exception:  # noqa: BLE001 - closing cannot be allowed to raise
            return
