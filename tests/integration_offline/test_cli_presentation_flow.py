"""Tier-3: the CLI's presentation flow, end to end and entirely offline.

The unit suites prove each part — theme, screens, reporter, menu, shell, argv — and
this tier crosses the seam they cannot: the *composition root* driving the real
presentation modules with a scripted person in front of them. What runs here is
`main()`, the real `Console`, the real Rich widgets, the real reporters and the real
menu catalogue; what does **not** run is anything that could need the outside world
— no SAT SOAP client, no FIEL or credential vault, no SQLite, no filesystem
artifact, no HTTP, no `DownloadUseCase`.

Determinism is not incidental:

- the clock is injected and frozen at ``2026-11-29 08:15``, so a stamp that appears
  is the stamp asserted;
- the terminal is a recorded `Console` with a declared width, and stdin is a
  string, so no assertion depends on the machine, the time or the TTY;
- the operation is a scripted fake that reports through the port and returns a
  code — there is no spinner timing to wait for and nothing sleeps.

The honest limitation: this tier cannot prove the *real* download flow reports as
it should, because no download exists yet. CLI-4 replaces the fake operation with
`DownloadUseCase` and keeps every assertion below unchanged.
"""

from __future__ import annotations

import io
from datetime import datetime

from rich.console import Console

from sat_descarga_masiva.application.ports.progress import (
    Activity,
    ProgressReporter,
    UnitProgress,
)
from sat_descarga_masiva.cli import screen
from sat_descarga_masiva.cli.main import Runtime, main
from sat_descarga_masiva.cli.menu import Action, Command
from sat_descarga_masiva.cli.shell import EXIT_INTERRUPTED, EXIT_SUCCESS

FIXED = datetime(2026, 11, 29, 8, 15)
STAMP = "29/11/2026 08:15"

CATALOGUE = (
    Action("s", "Salir", Command.EXIT),
    Action("x", "Ejecutar descarga", Command.DOWNLOAD),
)
"""A catalogue with one operation enabled, so the dispatch path is reachable.

The shipped catalogue enables only ``Salir`` until CLI-4 wires the real download;
this one exists to exercise the loop that CLI-4 will drive, without inventing a
second menu in production code.
"""


class _FrozenClock:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return FIXED


def _session(
    *lines: str, width: int = 100, terminal: bool = False
) -> tuple[Runtime, Console, _FrozenClock]:
    console = Console(
        file=io.StringIO(), width=width, force_terminal=terminal, color_system=None, record=True
    )
    clock = _FrozenClock()
    runtime = Runtime(
        console=console,
        stdin=io.StringIO("".join(f"{line}\n" for line in lines)),
        clock=clock,
        version="0.1.0",
    )
    return runtime, console, clock


def _reporting_operation(code: int, seen: list[str]) -> object:
    def _operation(reporter: ProgressReporter) -> int:
        reporter.waiting(Activity.CHECKING_CREDENTIALS)
        reporter.waiting(Activity.SUBMITTING_REQUEST)
        reporter.units_completed(UnitProgress(1, 2))
        reporter.units_completed(UnitProgress(2, 2))
        seen.append("operation")
        return code

    return _operation


# --- the statically rendered session ----------------------------------------


def test_a_redirected_session_draws_the_menu_and_leaves_cleanly() -> None:
    runtime, console, clock = _session("s", terminal=False)

    assert main([], runtime=runtime) == EXIT_SUCCESS

    text = console.export_text()
    assert screen.GREETING in text
    assert "[S] Salir" in text
    assert screen.DEFERRED_TITLE in text
    # A STATIC surface carries no chrome, so the clock is never consulted and the
    # rendering stays byte-reproducible.
    assert clock.calls == 0
    assert STAMP not in text
    assert "S A T" not in text


def test_a_redirected_session_keeps_every_deferred_option_visible() -> None:
    runtime, console, _ = _session("s", terminal=False)

    main([], runtime=runtime)

    text = console.export_text()
    for label in (
        "Descargar CFDI",
        "Procesar CFDI",
        "Historial de descargas",
        "Revisar documentos",
        "Exportaciones",
        "Configuración",
        "Verificar sistema",
    ):
        assert label in text


def test_an_unknown_key_reprompts_and_a_deferred_option_explains_itself() -> None:
    runtime, console, _ = _session("z", "d", "s", terminal=False)

    assert main([], runtime=runtime) == EXIT_SUCCESS

    text = console.export_text()
    assert "opción no reconocida" in text
    assert "Descargar CFDI: disponible próximamente" in text


def test_a_narrow_terminal_still_shows_the_only_real_action() -> None:
    runtime, console, _ = _session("s", width=40, terminal=False)

    main([], runtime=runtime)

    assert "[S] Salir" in console.export_text()


# --- the live session --------------------------------------------------------


def test_a_terminal_session_carries_the_stamp_and_the_motif() -> None:
    runtime, console, clock = _session("s", terminal=True)

    assert main([], runtime=runtime) == EXIT_SUCCESS

    text = console.export_text()
    assert STAMP in text
    assert clock.calls == 1
    assert "[S] Salir" in text


def test_no_animation_on_a_terminal_drops_the_chrome() -> None:
    runtime, console, clock = _session("s", terminal=True)

    assert main(["--no-animation"], runtime=runtime) == EXIT_SUCCESS

    assert clock.calls == 0
    assert STAMP not in console.export_text()


# --- an operation, driven through the real composition root ------------------


def test_an_operation_reports_and_returns_to_the_menu() -> None:
    seen: list[str] = []
    runtime, console, _ = _session("x", "s", terminal=True)

    code = main(
        [],
        runtime=runtime,
        actions=CATALOGUE,
        handlers={Command.DOWNLOAD: _reporting_operation(EXIT_SUCCESS, seen)},
    )

    assert code == EXIT_SUCCESS
    assert seen == ["operation"]
    assert "BIENVENIDO" in console.export_text()  # the menu came back afterwards


def test_a_failing_operation_decides_the_exit_code() -> None:
    seen: list[str] = []
    runtime, _, _ = _session("x", "s", terminal=True)

    code = main(
        [],
        runtime=runtime,
        actions=CATALOGUE,
        handlers={Command.DOWNLOAD: _reporting_operation(3, seen)},
    )

    assert code == 3


def test_a_presentation_failure_never_changes_the_run(monkeypatch) -> None:
    def _broken(*args: object, **kwargs: object) -> object:
        raise ValueError("builder defect")

    monkeypatch.setattr(screen, "activity_renderable", _broken)
    runtime, console, _ = _session("x", "s", terminal=True)

    code = main(
        [],
        runtime=runtime,
        actions=CATALOGUE,
        handlers={Command.DOWNLOAD: _reporting_operation(EXIT_SUCCESS, [])},
    )

    assert code == EXIT_SUCCESS
    assert "la presentación en vivo se detuvo" in console.export_text()


def test_an_interrupted_operation_exits_with_130() -> None:
    def _operation(reporter: ProgressReporter) -> int:
        reporter.waiting(Activity.POLLING)
        raise KeyboardInterrupt

    runtime, console, _ = _session("x", terminal=True)

    code = main([], runtime=runtime, actions=CATALOGUE, handlers={Command.DOWNLOAD: _operation})

    assert code == EXIT_INTERRUPTED
    assert "interrumpido" in console.export_text()


def test_the_run_is_repeatable_byte_for_byte() -> None:
    def _render() -> str:
        runtime, console, _ = _session("z", "d", "s", terminal=False)
        main([], runtime=runtime)
        return console.export_text()

    assert _render() == _render()
