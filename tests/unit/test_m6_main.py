"""M6-CLI-3E: one console, one mode decision, one exit code (§7b).

The composition root is the only place the CLI's objects are built, so it is the
only place these promises can be checked:

- **exactly one console** is created and the same one reaches the shell and the
  reporter factory — no second surface can open;
- **the mode comes from** :func:`resolve_animation_mode`, including
  ``--no-animation`` on a real terminal, and a non-TTY never animates;
- **the reporter is chosen from the mode**, and a STATIC run builds stable-line
  reporting (never a ``Live``);
- **the shell's exit code is the CLI's exit code** — help and version are ``0``, a
  refused argv is ``2``, and anything the shell returns is passed through;
- **``__main__.py`` only delegates**: it calls the composition root once and hands
  its code to ``SystemExit``.

Every test injects a recorded console, a string stdin and a frozen clock, so no
assertion depends on the real terminal, the real time or ``sys.argv``.
"""

from __future__ import annotations

import io
import runpy
from datetime import datetime

import pytest
from rich.console import Console

import sat_descarga_masiva.cli.main as cli_main
from sat_descarga_masiva.application.ports.progress import UnitProgress
from sat_descarga_masiva.cli.animation import AnimationMode
from sat_descarga_masiva.cli.main import Runtime, main, reporter_factory
from sat_descarga_masiva.cli.reporter import StaticProgressReporter
from sat_descarga_masiva.cli.rich_reporter import RichProgressReporter
from sat_descarga_masiva.cli.shell import EXIT_USAGE
from sat_descarga_masiva.cli.theme import default_theme

_FIXED = datetime(2026, 11, 29, 8, 15)


class _CountingClock:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return _FIXED


def _runtime(
    *lines: str, terminal: bool = False, clock: _CountingClock | None = None
) -> tuple[Runtime, Console]:
    console = Console(
        file=io.StringIO(), width=100, force_terminal=terminal, color_system=None, record=True
    )
    runtime = Runtime(
        console=console,
        stdin=io.StringIO("".join(f"{line}\n" for line in lines)),
        clock=clock or _CountingClock(),
        version="0.1.0",
    )
    return runtime, console


# --- argv-only paths --------------------------------------------------------


def test_version_prints_the_version_and_leaves() -> None:
    runtime, console = _runtime()

    assert main(["--version"], runtime=runtime) == 0
    assert console.export_text().strip() == "0.1.0"
    assert "BIENVENIDO" not in console.export_text()


def test_help_lists_every_option_and_leaves() -> None:
    runtime, console = _runtime()

    assert main(["--help"], runtime=runtime) == 0
    text = console.export_text()
    assert "--no-animation" in text
    assert "--version" in text
    assert "--help" in text


def test_a_refused_argument_is_reported_through_the_console() -> None:
    runtime, console = _runtime()

    assert main(["--nope"], runtime=runtime) == EXIT_USAGE
    text = console.export_text()
    assert "opción desconocida: --nope" in text
    assert "--help" in text


# --- mode and reporter choice ----------------------------------------------


def test_a_non_terminal_never_animates() -> None:
    clock = _CountingClock()
    runtime, console = _runtime("s", terminal=False, clock=clock)

    assert main([], runtime=runtime) == 0
    assert clock.calls == 0  # undecorated: no stamp, no clock read
    assert "BIENVENIDO" in console.export_text()


def test_a_terminal_animates_and_carries_the_stamp() -> None:
    clock = _CountingClock()
    runtime, console = _runtime("s", terminal=True, clock=clock)

    assert main([], runtime=runtime) == 0
    assert clock.calls == 1
    assert "29/11/2026 08:15" in console.export_text()


def test_no_animation_wins_over_a_real_terminal() -> None:
    clock = _CountingClock()
    runtime, console = _runtime("s", terminal=True, clock=clock)

    assert main(["--no-animation"], runtime=runtime) == 0
    assert clock.calls == 0
    assert "BIENVENIDO" in console.export_text()


def test_the_reporter_is_chosen_from_the_resolved_mode() -> None:
    console = Console(file=io.StringIO(), width=80, force_terminal=False, color_system=None)
    theme = default_theme(color_system=None, unicode=True)

    static_reporter = reporter_factory(console, AnimationMode.STATIC, theme)()
    live_reporter = reporter_factory(console, AnimationMode.LIVE, theme)()

    assert isinstance(static_reporter, StaticProgressReporter)
    assert isinstance(live_reporter, RichProgressReporter)
    live_reporter.close()


def test_a_static_reporter_writes_through_the_console_stream() -> None:
    stream = io.StringIO()
    console = Console(file=stream, width=80, force_terminal=False, color_system=None)
    reporter = reporter_factory(
        console, AnimationMode.STATIC, default_theme(color_system=None, unicode=True)
    )()

    reporter.units_completed(UnitProgress(1, 2))

    assert stream.getvalue() == "paquetes: 1/2\n"


# --- wiring ------------------------------------------------------------------


def test_the_same_console_reaches_the_shell_and_the_reporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, console = _runtime(terminal=True)
    captured: dict[str, object] = {}

    def _fake_shell(**kwargs: object) -> int:
        captured.update(kwargs)
        return 7

    monkeypatch.setattr(cli_main, "run_shell", _fake_shell)

    assert main([], runtime=runtime) == 7  # the shell's code is the CLI's code
    assert captured["console"] is console
    factory = captured["reporter_factory"]
    assert callable(factory)
    reporter = factory()
    assert isinstance(reporter, RichProgressReporter)
    assert reporter._console is console  # noqa: SLF001 - identity is the assertion
    reporter.close()


def test_exactly_one_console_is_created(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[Console] = []

    def _recording_console() -> Console:
        console = Console(file=io.StringIO(), width=80, force_terminal=False, color_system=None)
        made.append(console)
        return console

    monkeypatch.setattr(cli_main, "Console", _recording_console)
    runtime = cli_main.default_runtime()

    assert len(made) == 1
    assert runtime.console is made[0]


# --- delegation --------------------------------------------------------------


def test_the_dunder_main_hands_the_code_to_system_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_main, "main", lambda: 3)

    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("sat_descarga_masiva.cli.__main__", run_name="__main__")

    assert exit_info.value.code == 3


def test_main_defaults_to_the_shipped_catalogue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, _ = _runtime()
    captured: dict[str, object] = {}

    def _fake_shell(**kwargs: object) -> int:
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(cli_main, "run_shell", _fake_shell)
    main([], runtime=runtime)

    config = captured["config"]
    assert [action.key for action in config.actions] == ["s", "d", "p", "h", "r", "e", "c", "v"]
