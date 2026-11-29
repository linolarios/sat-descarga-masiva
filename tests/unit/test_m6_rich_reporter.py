"""M6-CLI-3B: one live cell, one reporter lock, and a non-raising surface (§7b).

The port says a reporter never raises and never influences the run; §7b says the
live path shows a fact immediately and an indeterminate wait animates without
inventing arithmetic. Those promises are only worth anything if they hold while a
background tick is redrawing, so this module drives the real concurrency edges
with ``threading.Event``/``Barrier`` handshakes and never with ``sleep``.

Four groups of tests:

- **one cell** — the reporter creates exactly one ``Live``, configured for a single
  unscreened transient region, and reuses it for the whole run;
- **containment** — the first ordinary failure degrades the reporter and is
  remembered; ``BaseException`` still propagates, and a *builder* defect is visible
  where builders are tested directly;
- **serialization** — a public update and a refresh tick never interleave, and the
  tick takes the same reporter-owned lock (Rich's private lock is never touched);
- **shutdown** — ``close()`` is idempotent, never joins while holding the lock,
  never joins its own thread, and cannot deadlock against an in-flight tick.

A ``join(timeout=…)`` here is a deadlock detector, not a timing assertion: nothing
asserts how long anything took.
"""

from __future__ import annotations

import io
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from rich.console import Console, RenderableType

from sat_descarga_masiva.application.ports.progress import (
    Activity,
    ProgressReporter,
    UnitProgress,
)
from sat_descarga_masiva.cli import rich_reporter, screen
from sat_descarga_masiva.cli.rich_reporter import RichProgressReporter
from sat_descarga_masiva.cli.theme import Theme, default_theme

_DEADLOCK = 5.0
"""Generous bound: only a real deadlock can fail on it."""


class _RecordingLive:
    """A ``Live`` double that records calls and can block or fail on demand."""

    def __init__(self, renderable: RenderableType, **kwargs: object) -> None:
        self.renderable = renderable
        self.kwargs = kwargs
        self.calls: list[str] = []
        self.stop_calls = 0
        self.stopped = False
        self.on_refresh: Callable[[], None] | None = None
        self.start_error: Exception | None = None
        self.update_error: Exception | None = None
        self.refresh_error: Exception | None = None

    def start(self, refresh: bool = True) -> None:
        self.calls.append("start")
        if self.start_error is not None:
            raise self.start_error

    def update(self, renderable: RenderableType, *, refresh: bool = False) -> None:
        if self.stopped:
            raise AssertionError("update on a stopped cell")
        self.calls.append("update")
        self.renderable = renderable
        if self.update_error is not None:
            raise self.update_error

    def refresh(self) -> None:
        if self.stopped:
            raise AssertionError("refresh on a stopped cell")
        self.calls.append("refresh")
        if self.on_refresh is not None:
            self.on_refresh()
        if self.refresh_error is not None:
            raise self.refresh_error

    def stop(self) -> None:
        self.calls.append("stop")
        self.stop_calls += 1
        self.stopped = True


class _LiveFactory:
    """Stands in for ``rich.live.Live``; hands every cell to the test."""

    def __init__(self) -> None:
        self.instances: list[_RecordingLive] = []

    def __call__(self, renderable: RenderableType, **kwargs: object) -> _RecordingLive:
        live = _RecordingLive(renderable, **kwargs)
        self.instances.append(live)
        return live

    @property
    def cell(self) -> _RecordingLive:
        assert len(self.instances) == 1, self.instances
        return self.instances[0]


class _TrackingLock:
    """An ``RLock`` that reports how deep it is held — for the join assertion."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.depth = 0
        self.acquisitions = 0

    def __enter__(self) -> bool:
        entered = self._lock.__enter__()
        self.depth += 1
        self.acquisitions += 1
        return entered

    def __exit__(self, *args: object) -> None:
        self.depth -= 1
        self._lock.__exit__(*args)


@pytest.fixture()
def cells(monkeypatch: pytest.MonkeyPatch) -> _LiveFactory:
    factory = _LiveFactory()
    monkeypatch.setattr(rich_reporter, "Live", factory)
    return factory


def _theme() -> Theme:
    return default_theme(color_system=None, unicode=True)


def _console() -> Console:
    return Console(
        file=io.StringIO(), width=80, force_terminal=False, color_system=None, record=True
    )


def _reporter(*, animate: bool = False, lock: _TrackingLock | None = None) -> RichProgressReporter:
    return RichProgressReporter(_console(), theme=_theme(), animate=animate, lock=lock)


def _drive(reporter: ProgressReporter) -> None:
    reporter.waiting(Activity.CHECKING_CREDENTIALS)
    reporter.units_completed(UnitProgress(1, 2))


# --- one cell, configured once ---------------------------------------------


def test_the_first_signal_creates_exactly_one_cell(cells: _LiveFactory) -> None:
    reporter = _reporter()

    _drive(reporter)

    assert len(cells.instances) == 1
    reporter.close()


def test_the_cell_is_one_unscreened_transient_region(cells: _LiveFactory) -> None:
    reporter = _reporter()

    _drive(reporter)

    kwargs = cells.cell.kwargs
    assert kwargs["auto_refresh"] is False  # the reporter owns every redraw
    assert kwargs["screen"] is False  # never take over the whole terminal
    assert kwargs["transient"] is True  # the cell leaves no trail behind it
    assert kwargs["redirect_stdout"] is False
    assert kwargs["redirect_stderr"] is False
    reporter.close()


def test_every_signal_is_one_update_and_one_refresh(cells: _LiveFactory) -> None:
    reporter = _reporter()

    _drive(reporter)

    assert cells.cell.calls == ["start", "update", "refresh", "update", "refresh"]
    reporter.close()


def test_one_cell_serves_the_whole_run(cells: _LiveFactory) -> None:
    reporter = _reporter()

    reporter.waiting(Activity.POLLING)
    reporter.units_completed(UnitProgress(1, 3))
    reporter.units_completed(UnitProgress(2, 3))
    reporter.close()

    assert len(cells.instances) == 1


def test_the_reporter_is_a_progress_reporter(cells: _LiveFactory) -> None:
    assert isinstance(_reporter(), ProgressReporter)


def test_an_unusable_refresh_rate_is_rejected_at_construction() -> None:
    with pytest.raises(ValueError, match="refresh_per_second"):
        RichProgressReporter(_console(), theme=_theme(), refresh_per_second=0)


def test_no_signal_is_drawn_after_close(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    before = list(cells.cell.calls)

    reporter.close()
    reporter.units_completed(UnitProgress(1, 1))

    assert cells.cell.calls == [*before, "stop"]


# --- containment ------------------------------------------------------------


def test_a_failing_cell_degrades_instead_of_raising(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    cells.cell.refresh_error = OSError("no space left on device")

    _drive(reporter)

    assert reporter.degraded
    assert isinstance(reporter.failure, OSError)


def test_a_failure_on_the_first_signal_is_absorbed(
    cells: _LiveFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _failing(renderable: RenderableType, **kwargs: object) -> _RecordingLive:
        live = _RecordingLive(renderable, **kwargs)
        live.start_error = OSError("gone")
        cells.instances.append(live)
        return live

    monkeypatch.setattr(rich_reporter, "Live", _failing)
    reporter = _reporter()

    reporter.waiting(Activity.POLLING)

    assert reporter.degraded
    assert isinstance(reporter.failure, OSError)


def test_degradation_is_terminal(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    cells.cell.refresh_error = OSError("gone")
    reporter.waiting(Activity.POLLING)
    calls_after_failure = list(cells.cell.calls)

    reporter.units_completed(UnitProgress(1, 2))

    assert reporter.degraded
    assert cells.cell.calls == calls_after_failure
    assert len(cells.instances) == 1


def test_the_first_failure_is_the_one_remembered(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    cells.cell.refresh_error = OSError("first")
    reporter.waiting(Activity.POLLING)
    cells.cell.refresh_error = ValueError("second")

    reporter.waiting(Activity.POLLING)

    assert isinstance(reporter.failure, OSError)
    assert str(reporter.failure) == "first"


def test_a_degraded_reporter_still_stops_its_cell(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    cells.cell.refresh_error = OSError("gone")

    reporter.waiting(Activity.POLLING)
    reporter.close()

    assert cells.cell.stop_calls == 1
    assert cells.cell.stopped


def test_a_builder_defect_does_not_escape_a_public_verb(
    cells: _LiveFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken(*args: object, **kwargs: object) -> RenderableType:
        raise ValueError("builder defect")

    monkeypatch.setattr(screen, "activity_renderable", _broken)
    reporter = _reporter()

    reporter.waiting(Activity.POLLING)

    assert reporter.degraded
    assert isinstance(reporter.failure, ValueError)


def test_a_builder_defect_is_visible_when_the_builder_is_tested_directly() -> None:
    # Zone A keeps the defect visible: the reporter contains it, the builder raises.
    with pytest.raises(KeyError):
        screen.activity_renderable("not-an-activity", theme=_theme())  # type: ignore[arg-type]


def test_keyboard_interrupt_propagates(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)

    def _interrupt() -> None:
        raise KeyboardInterrupt

    cells.cell.on_refresh = _interrupt

    with pytest.raises(KeyboardInterrupt):
        reporter.units_completed(UnitProgress(1, 2))


def test_system_exit_propagates(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)

    def _exit() -> None:
        raise SystemExit(2)

    cells.cell.on_refresh = _exit

    with pytest.raises(SystemExit):
        reporter.waiting(Activity.POLLING)


# --- serialization ----------------------------------------------------------


def test_the_refresh_path_takes_the_reporter_lock(cells: _LiveFactory) -> None:
    lock = _TrackingLock()
    reporter = _reporter(lock=lock)
    reporter.waiting(Activity.POLLING)
    baseline = lock.acquisitions

    reporter._refresh_once()

    assert lock.acquisitions == baseline + 1


def test_a_public_update_cannot_interleave_with_a_tick(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    cell = cells.cell
    entered, release = threading.Event(), threading.Event()

    def _block() -> None:
        entered.set()
        release.wait(_DEADLOCK)

    cell.on_refresh = _block
    tick = threading.Thread(target=reporter._refresh_once, name="tick")
    tick.start()
    assert entered.wait(_DEADLOCK)

    updated = threading.Event()

    def _update() -> None:
        reporter.units_completed(UnitProgress(2, 2))
        updated.set()

    writer = threading.Thread(target=_update, name="writer")
    writer.start()
    assert updated.wait(0.2) is False, "an update ran while a tick held the cell"

    release.set()
    assert updated.wait(_DEADLOCK)
    tick.join(timeout=_DEADLOCK)
    writer.join(timeout=_DEADLOCK)

    assert not tick.is_alive() and not writer.is_alive()
    assert cell.calls[-2:] == ["update", "refresh"]


def test_close_during_an_active_refresh_does_not_deadlock(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    cell = cells.cell
    entered, release = threading.Event(), threading.Event()

    def _block() -> None:
        entered.set()
        release.wait(_DEADLOCK)

    cell.on_refresh = _block
    tick = threading.Thread(target=reporter._refresh_once, name="tick")
    tick.start()
    assert entered.wait(_DEADLOCK)

    closed = threading.Event()

    def _close() -> None:
        reporter.close()
        closed.set()

    closer = threading.Thread(target=_close, name="closer")
    closer.start()
    assert closed.wait(0.2) is False, "close() completed while a tick held the cell"

    release.set()
    assert closed.wait(_DEADLOCK)
    tick.join(timeout=_DEADLOCK)
    closer.join(timeout=_DEADLOCK)

    assert not tick.is_alive()
    assert cell.stop_calls == 1


def test_a_degrade_racing_with_close_keeps_the_first_failure(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    cell = cells.cell
    cell.refresh_error = OSError("first")

    tick = threading.Thread(target=reporter._refresh_once, name="tick")
    tick.start()
    tick.join(timeout=_DEADLOCK)
    reporter.close()
    reporter.units_completed(UnitProgress(1, 2))

    assert isinstance(reporter.failure, OSError)
    assert cell.stop_calls == 1


# --- shutdown ---------------------------------------------------------------


def test_close_stops_the_cell_exactly_once(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)

    reporter.close()

    assert cells.cell.stop_calls == 1


def test_close_is_idempotent(cells: _LiveFactory) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)

    reporter.close()
    reporter.close()

    assert cells.cell.stop_calls == 1


def test_ownership_is_released_when_the_cell_stops(cells: _LiveFactory) -> None:
    # `Live.stop()` is what releases the console's live region; the double records
    # it, so the assertion stays on public behaviour instead of Rich's internals.
    reporter = _reporter()
    reporter.units_completed(UnitProgress(1, 2))
    cell = cells.cell

    reporter.close()

    assert cell.stop_calls == 1
    assert cell.stopped


def test_a_closed_reporter_leaves_the_console_usable() -> None:
    console = _console()
    first = RichProgressReporter(console, theme=_theme(), animate=False)
    first.units_completed(UnitProgress(1, 2))
    first.close()

    second = RichProgressReporter(console, theme=_theme(), animate=False)
    second.units_completed(UnitProgress(1, 2))
    second.close()

    assert not first.degraded
    assert not second.degraded


def test_the_context_manager_closes_even_when_the_operation_fails(
    cells: _LiveFactory,
) -> None:
    reporter = _reporter()

    with pytest.raises(RuntimeError, match="operation failed"), reporter:
        reporter.waiting(Activity.POLLING)
        raise RuntimeError("operation failed")

    assert cells.cell.stop_calls == 1


def test_close_never_joins_while_holding_the_lock(
    cells: _LiveFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _TrackingLock()
    reporter = RichProgressReporter(
        _console(), theme=_theme(), animate=True, refresh_per_second=50, lock=lock
    )
    reporter.waiting(Activity.POLLING)
    depths: list[int] = []
    original = threading.Thread.join

    def _recording_join(self: threading.Thread, timeout: float | None = None) -> None:
        depths.append(lock.depth)
        original(self, timeout)

    monkeypatch.setattr(threading.Thread, "join", _recording_join)

    reporter.close()

    assert depths == [0], "close() joined the monitor while holding the reporter lock"


def test_degrading_through_the_monitor_thread_never_joins(
    cells: _LiveFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    reporter = _reporter()
    reporter.waiting(Activity.POLLING)
    cells.cell.refresh_error = OSError("boom")
    joins: list[str] = []
    original = threading.Thread.join

    def _recording_join(self: threading.Thread, timeout: float | None = None) -> None:
        joins.append(self.name)
        original(self, timeout)

    monkeypatch.setattr(threading.Thread, "join", _recording_join)
    tick = threading.Thread(target=reporter._refresh_once, name="cli-progress-refresh")
    tick.start()
    original(tick, _DEADLOCK)

    assert joins == []
    assert not tick.is_alive()
    assert reporter.degraded


def test_no_private_rich_lock_is_referenced() -> None:
    source = Path(rich_reporter.__file__).read_text(encoding="utf-8")

    assert "live._lock" not in source
    assert "_live._lock" not in source
