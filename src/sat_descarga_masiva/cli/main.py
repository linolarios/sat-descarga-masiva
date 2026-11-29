"""The presentation composition root — and only that (§7b).

This is the one place where the CLI's objects are built and wired: the console, the
theme, the animation mode, the clock, the line input, the menu catalogue and the
reporter factory. It owns no adapter, no use case, no credential, no database and
no fiscal rule; CLI-4 will hand it the real Download handler and nothing here will
need to change shape.

Three decisions are worth naming:

- **One console, injected everywhere.** The shell draws through it and the live
  reporter animates inside it, so no module can open a second surface (§7b console
  ownership). A caller may pass one in, which is how a test captures output.
- **The mode is not re-decided.** :func:`resolve_animation_mode` already owns the
  flag/TTY rule; this module consumes its answer and never reimplements it.
- **An uninstalled tree still runs.** The version falls back to ``dev`` and the
  theme to a colourless one, because a missing capability must degrade the picture,
  not the program.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, TextIO, cast

from rich.console import Console

from sat_descarga_masiva.application.ports.progress import ProgressReporter
from sat_descarga_masiva.cli import screen
from sat_descarga_masiva.cli.animation import AnimationMode, resolve_animation_mode
from sat_descarga_masiva.cli.clock import Clock, local_now
from sat_descarga_masiva.cli.input import StreamInput
from sat_descarga_masiva.cli.menu import MENU_ACTIONS, Action, Command
from sat_descarga_masiva.cli.options import UsageError, parse_options
from sat_descarga_masiva.cli.reporter import StaticProgressReporter
from sat_descarga_masiva.cli.rich_reporter import RichProgressReporter
from sat_descarga_masiva.cli.shell import (
    EXIT_SUCCESS,
    EXIT_USAGE,
    Handler,
    ReporterFactory,
    ShellConfig,
    run_shell,
)
from sat_descarga_masiva.cli.theme import Theme, default_theme
from sat_descarga_masiva.cli.version import cli_version

__all__ = ["Runtime", "main"]

_UNICODE_PROBE: Final = "›"
"""One glyph the theme actually uses, for the encoding probe."""


@dataclass(frozen=True)
class Runtime:
    """The three injected facts a run cannot invent: surface, input, time.

    Bundled so the composition root stays a small function with keyword-only
    injection, and so a test can drive the whole CLI with a recorded console and a
    string stream without patching globals.
    """

    console: Console
    stdin: TextIO
    clock: Clock
    version: str


def main(
    argv: Sequence[str] | None = None,
    *,
    runtime: Runtime | None = None,
    handlers: Mapping[Command, Handler] | None = None,
    actions: Sequence[Action] | None = None,
) -> int:
    """Parse argv, compose the presentation layer, run the shell, return its code.

    ``actions`` defaults to the shipped catalogue; it is injectable so the whole
    dispatch path can be driven offline (CLI-3G) without inventing a second menu,
    and CLI-4 keeps using the default.
    """
    active = runtime if runtime is not None else default_runtime()
    theme = default_theme(
        color_system=active.console.color_system, unicode=_supports_unicode(active.console)
    )
    try:
        options = parse_options(sys.argv[1:] if argv is None else argv)
    except UsageError as error:
        _report_usage(active.console, theme, error)
        return EXIT_USAGE
    if options.show_help:
        active.console.print(screen.help_text(theme))
        return EXIT_SUCCESS
    if options.show_version:
        active.console.print(active.version)
        return EXIT_SUCCESS
    animation = resolve_animation_mode(
        no_animation=options.no_animation, is_tty=active.console.is_terminal
    )
    return run_shell(
        console=active.console,
        config=ShellConfig(
            animation=animation,
            theme=theme,
            clock=active.clock,
            version=active.version,
            actions=MENU_ACTIONS if actions is None else actions,
        ),
        input=StreamInput(active.stdin),
        handlers=dict(handlers or {}),
        reporter_factory=reporter_factory(active.console, animation, theme),
    )


def default_runtime() -> Runtime:
    """The production surface: the process's console, stdin, clock and version."""
    return Runtime(console=Console(), stdin=sys.stdin, clock=local_now, version=cli_version())


def reporter_factory(console: Console, animation: AnimationMode, theme: Theme) -> ReporterFactory:
    """The reporter a dispatch gets: live for a terminal, stable lines otherwise.

    Built per dispatch on purpose — one operation, one live region, closed when the
    operation returns. ``STATIC`` never constructs a ``Live`` at all, so
    ``--no-animation`` and a redirected log cannot animate even by accident.
    """
    if animation is AnimationMode.LIVE:

        def _live() -> ProgressReporter:
            return RichProgressReporter(console, theme=theme)

        return _live

    stream = cast("TextIO", console.file)

    def _static() -> ProgressReporter:
        return StaticProgressReporter(stream)

    return _static


def _report_usage(console: Console, theme: Theme, error: UsageError) -> None:
    """Explain a refused argv through the owned console, never through a traceback."""
    console.print(screen.notice(str(error), theme=theme))
    console.print(screen.notice("usa --help para ver las opciones", theme=theme))


def _supports_unicode(console: Console) -> bool:
    """Whether the console's stream can encode the theme's glyphs."""
    encoding = getattr(console.file, "encoding", None)
    if not isinstance(encoding, str) or not encoding:
        return True
    try:
        _UNICODE_PROBE.encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True
