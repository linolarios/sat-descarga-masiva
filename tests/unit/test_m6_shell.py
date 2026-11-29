"""M6-CLI-3D: the loop draws, reads, dispatches, and owns no rule of its own (§7b).

The shell is deliberately the thinnest interesting part of the CLI: it composes the
screen from an already-resolved config, resolves one line against one catalogue, and
hands a handler a reporter. What is worth testing is therefore *behaviour*, not
layout:

- ``Salir`` and end-of-input both end the run with ``0``;
- an unknown key re-prompts instead of exiting, and a deferred option explains
  itself without dispatching anything;
- a handler's exit code is passed through untouched, and its reporter is built per
  dispatch;
- ``Ctrl-C`` is ``130`` — at the prompt and inside an operation — with the live
  region torn down first;
- the header is decorated only when the mode is ``LIVE``, so a ``STATIC`` run never
  reads the clock at all.

Every test drives a recorded console and a scripted input; nothing reads the real
terminal, the real clock or ``sys.argv``.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

import pytest
from rich.console import Console

from sat_descarga_masiva.application.ports.progress import (
    Activity,
    ProgressReporter,
    UnitProgress,
)
from sat_descarga_masiva.cli.animation import AnimationMode
from sat_descarga_masiva.cli.menu import MENU_ACTIONS, Action, Command
from sat_descarga_masiva.cli.rich_reporter import RichProgressReporter
from sat_descarga_masiva.cli.shell import (
    EXIT_INTERRUPTED,
    EXIT_SUCCESS,
    ShellConfig,
    run_shell,
)
from sat_descarga_masiva.cli.theme import default_theme

_FIXED = datetime(2026, 11, 29, 8, 15)


class _ScriptedInput:
    def __init__(self, *lines: str) -> None:
        self._lines = list(lines)
        self.reads = 0

    def read(self) -> str | None:
        self.reads += 1
        return self._lines.pop(0) if self._lines else None


class _CountingClock:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return _FIXED


class _FakeReporter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def waiting(self, activity: Activity) -> None:
        self.calls.append(f"waiting:{activity.value}")

    def units_completed(self, progress: UnitProgress) -> None:
        self.calls.append(f"units:{progress.completed}/{progress.total}")


def _console(*, width: int = 100, terminal: bool = False) -> Console:
    return Console(
        file=io.StringIO(),
        width=width,
        force_terminal=terminal,
        color_system=None,
        record=True,
    )


def _config(
    *,
    animation: AnimationMode = AnimationMode.STATIC,
    clock: _CountingClock | None = None,
    actions: Sequence[Action] = MENU_ACTIONS,
) -> ShellConfig:
    return ShellConfig(
        animation=animation,
        theme=default_theme(color_system=None, unicode=True),
        clock=clock or _CountingClock(),
        version="0.1.0",
        actions=actions,
    )


def _run(
    console: Console,
    *lines: str,
    config: ShellConfig | None = None,
    actions: Sequence[Action] = MENU_ACTIONS,
    handlers: Mapping[Command, Callable[[ProgressReporter], int]] | None = None,
    reporters: Callable[[], ProgressReporter] | None = None,
) -> int:
    return run_shell(
        console=console,
        config=config or _config(actions=actions),
        input=_ScriptedInput(*lines),
        handlers=handlers or {},
        reporter_factory=reporters or _FakeReporter,
    )


def _live_factory(console: Console) -> Callable[[], ProgressReporter]:
    return lambda: RichProgressReporter(
        console, theme=default_theme(color_system=None, unicode=True), animate=False
    )


# --- leaving ----------------------------------------------------------------


def test_salir_ends_the_run_with_success() -> None:
    assert _run(_console(), "s") == EXIT_SUCCESS


def test_end_of_input_ends_the_run_with_success() -> None:
    assert _run(_console()) == EXIT_SUCCESS


def test_an_empty_line_only_asks_again() -> None:
    console = _console()

    assert _run(console, "", "  ", "s") == EXIT_SUCCESS
    assert console.export_text().count("BIENVENIDO") == 3


def test_the_prompt_is_drawn_before_each_read() -> None:
    console = _console()

    _run(console, "s")

    assert "Opción" in console.export_text()


# --- refusals and deferred options ------------------------------------------


def test_an_unknown_key_explains_itself_and_keeps_the_session() -> None:
    console = _console()

    assert _run(console, "z", "s") == EXIT_SUCCESS
    assert "opción no reconocida" in console.export_text()


def test_a_deferred_option_dispatches_nothing_and_explains_itself() -> None:
    console = _console()
    calls: list[str] = []

    def _download(reporter: ProgressReporter) -> int:
        calls.append("download")
        return 0

    code = _run(console, "d", "s", handlers={Command.DOWNLOAD: _download})

    assert code == EXIT_SUCCESS
    assert calls == []
    assert "Descargar CFDI: disponible próximamente" in console.export_text()


# --- dispatch ---------------------------------------------------------------

_OPERATIONS = (
    Action("s", "Salir", Command.EXIT),
    Action("x", "Ejecutar", Command.HEALTH),
)


def _operation_returning(code: int, *, calls: list[str]) -> Callable[[ProgressReporter], int]:
    def _operation(reporter: ProgressReporter) -> int:
        calls.append("operation")
        reporter.waiting(Activity.POLLING)
        return code

    return _operation


def test_a_handler_runs_once_and_its_code_is_passed_through() -> None:
    calls: list[str] = []

    code = _run(
        _console(),
        "x",
        "s",
        actions=_OPERATIONS,
        handlers={Command.HEALTH: _operation_returning(0, calls=calls)},
    )

    assert code == EXIT_SUCCESS
    assert calls == ["operation"]


def test_a_failing_operation_ends_the_run_with_its_own_code() -> None:
    calls: list[str] = []

    code = _run(
        _console(),
        "x",
        "s",
        actions=_OPERATIONS,
        handlers={Command.HEALTH: _operation_returning(3, calls=calls)},
    )

    assert code == 3


def test_each_dispatch_gets_its_own_reporter() -> None:
    built: list[_FakeReporter] = []

    def _factory() -> _FakeReporter:
        reporter = _FakeReporter()
        built.append(reporter)
        return reporter

    _run(
        _console(),
        "x",
        "x",
        "s",
        actions=_OPERATIONS,
        handlers={Command.HEALTH: _operation_returning(0, calls=[])},
        reporters=_factory,
    )

    assert len(built) == 2
    assert all(reporter.calls == ["waiting:polling"] for reporter in built)


# --- interrupts and decoration ---------------------------------------------


class _InterruptingInput:
    def read(self) -> str | None:
        raise KeyboardInterrupt


def test_an_interrupt_at_the_prompt_exits_with_130() -> None:
    console = _console()

    code = run_shell(
        console=console,
        config=_config(),
        input=_InterruptingInput(),
        handlers={},
        reporter_factory=_FakeReporter,
    )

    assert code == EXIT_INTERRUPTED
    assert "interrumpido" in console.export_text()


def test_an_interrupt_inside_an_operation_tears_down_the_live_region() -> None:
    console = _console()

    def _operation(reporter: ProgressReporter) -> int:
        reporter.waiting(Activity.POLLING)
        raise KeyboardInterrupt

    code = _run(
        console,
        "x",
        "s",
        actions=_OPERATIONS,
        handlers={Command.HEALTH: _operation},
        reporters=_live_factory(console),
    )

    assert code == EXIT_INTERRUPTED
    # A fresh live region on the same console still works: the first one was stopped.
    with RichProgressReporter(
        console, theme=default_theme(color_system=None, unicode=True), animate=False
    ) as reporter:
        reporter.waiting(Activity.POLLING)
        assert not reporter.degraded


def test_a_static_run_never_reads_the_clock() -> None:
    clock = _CountingClock()

    _run(_console(), "s", config=_config(clock=clock))

    assert clock.calls == 0


def test_a_live_run_draws_the_stamp_for_each_prompt() -> None:
    clock = _CountingClock()
    console = _console()

    _run(console, "s", config=_config(animation=AnimationMode.LIVE, clock=clock))

    assert clock.calls == 1
    assert "29/11/2026 08:15" in console.export_text()


def test_a_degraded_reporter_is_reported_without_changing_the_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sat_descarga_masiva.cli import screen

    console = _console()

    def _broken(*args: object, **kwargs: object) -> object:
        raise ValueError("builder defect")

    def _operation(reporter: ProgressReporter) -> int:
        reporter.waiting(Activity.POLLING)
        return 0

    monkeypatch.setattr(screen, "activity_renderable", _broken)
    code = _run(
        console,
        "x",
        "s",
        actions=_OPERATIONS,
        handlers={Command.HEALTH: _operation},
        reporters=_live_factory(console),
    )

    assert code == EXIT_SUCCESS
    assert "la presentación en vivo se detuvo" in console.export_text()
