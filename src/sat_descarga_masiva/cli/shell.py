"""The interactive loop: draw a screen, read a line, dispatch — nothing else (§7b).

Everything the loop needs was decided before it started: the animation mode, the
theme, the clock, the version and the catalogue arrive in one :class:`ShellConfig`,
and the loop only composes them. It owns no business rule, no adapter and no exit
code of its own — a handler returns one and the loop passes it through.

Four behaviours are deliberate:

- **One screen per prompt.** The menu is drawn again for each line, which is how a
  person sees a fresh header stamp without any timer running. Nothing animates
  between prompts.
- **Deferred options explain themselves.** A row without a handler prints why and
  returns to the prompt; it never pretends to be disabled silently and never
  exits.
- **Interrupts are a navigation event, not a crash.** ``Ctrl-C`` tears the live
  region down (through the reporter's own context manager, if it has one) and
  returns ``130`` — the shell's only opinion about an exit code.
- **End of input ends the run cleanly.** A pipe or a closed stdin is ``0``, not a
  spin and not an error.

The reporter is built per dispatch by the injected factory, so each operation gets
its own single-use live region, and a STATIC run never constructs one at all.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from rich.console import Console

from sat_descarga_masiva.application.ports.progress import ProgressReporter
from sat_descarga_masiva.cli import screen
from sat_descarga_masiva.cli.animation import AnimationMode
from sat_descarga_masiva.cli.clock import Clock
from sat_descarga_masiva.cli.input import LineInput
from sat_descarga_masiva.cli.menu import MENU_ACTIONS, Action, Command, resolve
from sat_descarga_masiva.cli.rich_reporter import RichProgressReporter
from sat_descarga_masiva.cli.theme import Theme

__all__ = [
    "EXIT_INTERRUPTED",
    "EXIT_SUCCESS",
    "EXIT_USAGE",
    "Handler",
    "ReporterFactory",
    "ShellConfig",
    "run_shell",
]

EXIT_SUCCESS: Final = 0
"""The run finished, or the user chose ``Salir``, or input ended."""

EXIT_USAGE: Final = 2
"""argv could not be honoured — the conventional usage-error code."""

EXIT_INTERRUPTED: Final = 130
"""Interrupted by the user (``128 + SIGINT``), after the live region was torn down."""

Handler = Callable[[ProgressReporter], int]
"""An operation: it reports through the reporter it is given and returns its code."""

ReporterFactory = Callable[[], ProgressReporter]
"""Builds a single-use reporter for one dispatch."""


@dataclass(frozen=True)
class ShellConfig:
    """Everything the loop draws with, resolved once by the composition root."""

    animation: AnimationMode
    theme: Theme
    clock: Clock
    version: str
    actions: Sequence[Action] = MENU_ACTIONS


def run_shell(
    *,
    console: Console,
    config: ShellConfig,
    input: LineInput,
    handlers: Mapping[Command, Handler],
    reporter_factory: ReporterFactory,
) -> int:
    """Draw, read, dispatch until a handler exits, the user leaves, or input ends."""
    chrome = screen.Chrome(
        version=config.version,
        clock=config.clock,
        decorated=config.animation is AnimationMode.LIVE,
    )
    try:
        while True:
            console.print(
                screen.idle_screen(
                    console.width, chrome=chrome, theme=config.theme, actions=config.actions
                )
            )
            console.print(screen.prompt_text(config.theme), end="")
            line = input.read()
            console.print()
            if line is None:
                return EXIT_SUCCESS
            code = _dispatch(
                line,
                console=console,
                config=config,
                handlers=handlers,
                reporter_factory=reporter_factory,
            )
            if code is not None:
                return code
    except KeyboardInterrupt:
        console.print(screen.notice("interrumpido", theme=config.theme))
        return EXIT_INTERRUPTED


def _dispatch(
    line: str,
    *,
    console: Console,
    config: ShellConfig,
    handlers: Mapping[Command, Handler],
    reporter_factory: ReporterFactory,
) -> int | None:
    """Act on one line; ``None`` means "ask again", an int means "exit with this"."""
    text = line.strip()
    if not text:
        return None
    action = resolve(text, config.actions)
    if action is None:
        console.print(screen.notice("opción no reconocida", theme=config.theme))
        return None
    if action.command is Command.EXIT:
        return EXIT_SUCCESS
    handler = handlers.get(action.command) if action.command is not None else None
    if handler is None:
        console.print(screen.notice(f"{action.label}: disponible próximamente", theme=config.theme))
        return None
    code = _run_handler(handler, console=console, config=config, reporter_factory=reporter_factory)
    # A successful operation returns to the menu; a failing one ends the run with
    # its own code, so the caller's exit status is never invented here.
    return code if code != EXIT_SUCCESS else None


def _run_handler(
    handler: Handler,
    *,
    console: Console,
    config: ShellConfig,
    reporter_factory: ReporterFactory,
) -> int:
    """Run one operation with its own reporter, and pass its code through untouched."""
    reporter = reporter_factory()
    if isinstance(reporter, RichProgressReporter):
        with reporter:
            code = handler(reporter)
        degraded = reporter.degraded
    else:
        code = handler(reporter)
        degraded = False
    if degraded:
        # Presentation only: the run's outcome and exit code are already decided.
        console.print(screen.notice("la presentación en vivo se detuvo", theme=config.theme))
    return code
