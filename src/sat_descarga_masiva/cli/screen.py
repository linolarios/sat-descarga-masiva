"""Pure canonical value → Rich renderable builders (§7b).

Every function here takes canonical values plus a :class:`~sat_descarga_masiva.cli.theme.Theme`
and returns a renderable. No stream is written, no clock is read unless it was
injected for the header, and nothing is global — which is what lets a test assert
the *text* of a screen instead of a frame, and lets the same builders serve the
live path and the static one.

Five invariants are structural:

- **Decoration is never semantic.** The header stamp and the wide-only motif say
  nothing about the run. They are drawn only when the caller says the surface is
  decorated (a live terminal), so a redirected log, CI and ``--no-animation``
  carry neither — and a STATIC rendering stays byte-reproducible without a clock.
- **The clock is consulted last and least.** It is read once per decorated header
  and never at all when the header is narrow or undecorated, so no screen can
  depend on it by accident.
- **Availability is not width.** Density changes layout only; the enabled key and
  every deferred label survive every width (§7b).
- **No invented arithmetic.** A determinate display shows the real completed and
  total units the port carried. There is no percentage, no ETA and no reset hour
  anywhere in this module, and the bar's width is a constant so the picture cannot
  imply precision the facts do not have.
- **Outcomes keep their own words.** Terminal panels print the canonical summary
  lines from :mod:`sat_descarga_masiva.cli.render`; they do not re-label, reorder
  or decorate the facts.

Layout constants live here rather than in the shell so the densities are one
readable table a test can pin.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from rich.columns import Columns
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.spinner import Spinner
from rich.text import Text

from sat_descarga_masiva.application.ports.progress import Activity, UnitProgress
from sat_descarga_masiva.cli.clock import Clock
from sat_descarga_masiva.cli.labels import activity_label
from sat_descarga_masiva.cli.menu import Action, deferred_actions, enabled_actions
from sat_descarga_masiva.cli.render import error_lines, progress_line, summary_lines
from sat_descarga_masiva.cli.theme import Theme
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.errors import SatClientError
from sat_descarga_masiva.domain.model.results import DownloadOutcome

__all__ = [
    "APP_TITLE",
    "ART_MIN_WIDTH",
    "CLOCK_MIN_WIDTH",
    "VERSION_MIN_WIDTH",
    "Chrome",
    "activity_renderable",
    "action_list",
    "deferred_block",
    "download_help_text",
    "error_panel",
    "header",
    "help_text",
    "idle_screen",
    "notice",
    "outcome_panel",
    "placeholder",
    "progress_renderable",
    "prompt_text",
    "stamp_line",
]

APP_TITLE: Final = "SAT-CFDI CONTABILIDAD"
GREETING: Final = "¡BIENVENIDO, CONTA!"
QUESTION: Final = "¿Qué quieres hacer hoy?"
DEFERRED_TITLE: Final = "PRÓXIMAMENTE"

VERSION_MIN_WIDTH: Final = 48
"""Below this the title is the whole header: no version, no frame, no promise."""

CLOCK_MIN_WIDTH: Final = 64
"""From here a decorated header may carry the stamp — normal density and wider."""

ART_MIN_WIDTH: Final = 96
"""Wide only: the motif shares the row with the copy, never above it."""

BAR_WIDTH: Final = 20
"""A determinate bar's fixed width, so the picture never encodes terminal width."""

_STAMP_FORMAT: Final = "%d/%m/%Y %H:%M"
"""es-MX day/month/year and a 24-hour clock: no locale, no ambiguity, no timezone."""

_SAT_WORKSTATION_ART: Final[tuple[str, ...]] = (
    "  ┌──────────────┐",
    "  │  ▄▄▄▄▄▄▄▄▄▄  │",
    "  │  █  S A T  █ │",
    "  │  ▀▀▀▀▀▀▀▀▀▀  │",
    "  └───────┬──────┘",
    "          │",
    "     ┌────┴─────┐",
    "     │ ▓▓▓▓▓▓▓▓ │",
    "     │ ▓▓▓▓▓▓▓▓ │",
    "     └──────────┘",
)
"""A wide-only decorative motif: a SAT window above a workstation.

Not a status light, not a progress meter, not a health indicator — nothing in it
changes with the run. Drawn only when the surface is decorated and wide; omitted
rather than emulated when the stream cannot carry box-drawing characters.
"""


# --- header and idle screen --------------------------------------------------


@dataclass(frozen=True)
class Chrome:
    """Everything decorative the shell knows, in one value.

    ``decorated`` is the caller's judgement that the surface may carry chrome at
    all — a live terminal, not a redirected log, CI or ``--no-animation``. Keeping
    it beside the clock means the *only* way to draw a stamp is to have declared
    the surface decorated, and an undecorated screen can never read the time by
    accident.
    """

    version: str
    clock: Clock
    decorated: bool


def stamp_line(now: datetime) -> str:
    """The header stamp for an instant, formatted without locale or timezone name."""
    return now.strftime(_STAMP_FORMAT)


def header(width: int, *, chrome: Chrome, theme: Theme) -> RenderableType:
    """The top line: the product, and — when the surface allows — stamp and version.

    ``chrome.clock`` is called only in the decorated, wide-enough case, so an
    undecorated or narrow header never reads the time at all.
    """
    title = Text(APP_TITLE, style=theme.title)
    if width < VERSION_MIN_WIDTH:
        return title
    right = f"v{chrome.version}"
    if chrome.decorated and width >= CLOCK_MIN_WIDTH:
        right = f"{stamp_line(chrome.clock())}   {right}"
    return Columns([title, Text(right, style=theme.muted)], expand=True)


def action_list(actions: Sequence[Action], *, theme: Theme) -> RenderableType:
    """Every enabled action as ``[S] Salir``: the key is what a user may type."""
    lines = [
        Text.assemble((f"[{action.key.upper()}] ", theme.accent), (action.label, ""))
        for action in enabled_actions(actions)
    ]
    return Group(*lines) if lines else Text("")


def deferred_block(actions: Sequence[Action], *, theme: Theme) -> RenderableType:
    """Announced-but-disabled options: labels only, under one clear heading.

    No key is shown, because a key that does nothing is a promise the CLI cannot
    keep; §7b asks for the option to be visible, not for it to be typable.
    """
    deferred = deferred_actions(actions)
    if not deferred:
        return Text("")
    lines = [Text(DEFERRED_TITLE, style=theme.muted)]
    lines.extend(Text(f"{theme.bullet} {action.label}", style=theme.muted) for action in deferred)
    return Group(*lines)


def idle_screen(
    width: int, *, chrome: Chrome, theme: Theme, actions: Sequence[Action]
) -> RenderableType:
    """The menu screen, one renderable, at whatever density ``width`` allows."""
    head = header(width, chrome=chrome, theme=theme)
    body = _idle_body(width=width, theme=theme, chrome=chrome, actions=actions)
    return Group(head, Text(""), body)


def _idle_body(
    *, width: int, theme: Theme, chrome: Chrome, actions: Sequence[Action]
) -> RenderableType:
    copy = Group(
        Text(GREETING, style=theme.title),
        Text(QUESTION, style=theme.muted),
        Text(""),
        action_list(actions, theme=theme),
        Text(""),
        deferred_block(actions, theme=theme),
    )
    if _shows_art(width=width, theme=theme, decorated=chrome.decorated):
        content: RenderableType = Columns(
            [Text("\n".join(_SAT_WORKSTATION_ART), style=theme.accent), copy],
            expand=False,
            padding=(0, 3),
        )
    else:
        content = copy
    if width < VERSION_MIN_WIDTH:
        return content
    return Panel(
        content,
        box=theme.box,
        border_style=theme.accent,
        padding=(1, 2),
    )


def _shows_art(*, width: int, theme: Theme, decorated: bool) -> bool:
    """The motif is wide, decorated and Unicode-only — never emulated."""
    return decorated and theme.unicode and width >= ART_MIN_WIDTH


# --- in-flight facts ---------------------------------------------------------


def placeholder() -> RenderableType:
    """An empty cell: what a live region shows before the first signal arrives."""
    return Text("")


def activity_renderable(activity: Activity, *, theme: Theme) -> RenderableType:
    """The indeterminate display: what the run is doing, with no ratio at all.

    A spinner is safe here precisely because it measures nothing — it cannot be
    read as progress. The ASCII frame set is used when the stream cannot carry the
    braille one, so the same fact animates on every terminal.
    """
    text = Text(f" {activity_label(activity)}", style=theme.accent)
    return Spinner("dots" if theme.unicode else "line", text, style=theme.accent)


def progress_renderable(
    progress: UnitProgress, *, theme: Theme, unit_label: str = "paquetes"
) -> RenderableType:
    """The determinate display: a real bar over a real total, plus the same ratio.

    Width is constant and percentages are absent by construction, so the bar can
    only be as precise as the two integers it was given. A stream that cannot carry
    Unicode gets the ratio alone: Rich's bar is drawn with box characters, and
    printing them where they cannot be encoded would be worse than omitting them.
    """
    label = Text(f" {progress_line(progress, unit_label=unit_label)}", style=theme.accent)
    if not theme.unicode:
        return label
    bar = ProgressBar(total=progress.total, completed=progress.completed, width=BAR_WIDTH)
    return Columns([bar, label], expand=False, padding=(0, 0))


# --- terminal outcomes -------------------------------------------------------


def outcome_panel(outcome: DownloadOutcome, *, theme: Theme) -> RenderableType:
    """A finished run as a panel: the canonical summary lines, nothing added."""
    style = _outcome_style(outcome.classification, theme)
    return Panel(
        Text("\n".join(summary_lines(outcome))),
        title="RESULTADO",
        title_align="left",
        box=theme.box,
        border_style=style,
        padding=(1, 2),
    )


def error_panel(error: SatClientError, *, theme: Theme) -> RenderableType:
    """A technical failure as a panel: the safe lines from ``render.error_lines``.

    The exception's own message and repr stay out of the panel, so English engine
    prose and any secret it might carry cannot reach the terminal.
    """
    return Panel(
        Text("\n".join(error_lines(error))),
        title="ERROR",
        title_align="left",
        box=theme.box,
        border_style=theme.danger,
        padding=(1, 2),
    )


def notice(text: str, *, theme: Theme) -> RenderableType:
    """One muted line — a re-prompt hint, never a result."""
    return Text(f"{theme.bullet} {text}", style=theme.muted)


def prompt_text(theme: Theme) -> RenderableType:
    """The input prompt, so the glyph and its spacing come from the theme."""
    return Text(f"{theme.prompt} Opción ", style=theme.accent)


def help_text(theme: Theme) -> RenderableType:
    """``--help`` copy: usage, then every option this CLI actually parses."""
    lines = (
        Text("uso: sat-descarga-masiva [--no-animation] [--version] [--help]", style=theme.title),
        Text(""),
        Text("opciones", style=theme.muted),
        Text(f"{theme.bullet} --no-animation   sin animación, líneas estables"),
        Text(f"{theme.bullet} --version        versión instalada"),
        Text(f"{theme.bullet} --help           esta ayuda"),
    )
    return Group(*lines)


def download_help_text(theme: Theme) -> RenderableType:
    """``--help`` copy for the downloader: usage, then every flag it actually parses.

    The last block states the two modes and the all-or-nothing rule, because that rule
    is the one thing a person cannot discover from a flag list: passing ``--rfc``
    without ``--hasta`` is refused, not prompted for.
    """
    lines = (
        Text(
            "uso: SAT-Descargar --data-root CARPETA --rfc RFC "
            "--desde AAAA-MM --hasta AAAA-MM [--ambiente produccion|pruebas]",
            style=theme.title,
        ),
        Text("     SAT-Descargar [--data-root CARPETA] [--no-animation] [--version] [--help]"),
        Text(""),
        Text("opciones", style=theme.muted),
        Text(f"{theme.bullet} --data-root CARPETA  raíz de datos: <CARPETA>/<RFC>/identidad/"),
        Text(f"{theme.bullet} --rfc RFC            contribuyente a descargar"),
        Text(f"{theme.bullet} --desde AAAA-MM      primer mes, inclusive"),
        Text(f"{theme.bullet} --hasta AAAA-MM      último mes, inclusive"),
        Text(f"{theme.bullet} --ambiente NOMBRE    produccion (por omisión) o pruebas"),
        Text(f"{theme.bullet} --no-animation       sin animación, líneas estables"),
        Text(f"{theme.bullet} --version           versión instalada"),
        Text(f"{theme.bullet} --help              esta ayuda"),
        Text(""),
        Text("modos", style=theme.muted),
        Text(f"{theme.bullet} sin --rfc: asistente interactivo, ambiente de producción"),
        Text(
            f"{theme.bullet} con --rfc: los cuatro datos son obligatorios; "
            "un conjunto incompleto se rechaza"
        ),
    )
    return Group(*lines)


def _outcome_style(classification: ErrorClassification, theme: Theme) -> str:
    """One border colour per terminal class — a presentation choice, not a verdict.

    ``NOT_FOUND`` is muted rather than dangerous: §7 says an empty range is a legal
    answer, so it must not look like a failure. ``QUOTA_WAIT`` warns, because the
    work really is pending and nothing was downloaded.
    """
    if classification is ErrorClassification.OK:
        return theme.success
    if classification is ErrorClassification.NOT_FOUND:
        return theme.muted
    if classification in {
        ErrorClassification.QUOTA_WAIT,
        ErrorClassification.RETRY,
        ErrorClassification.PARTITION,
        ErrorClassification.DUPLICATE,
    }:
        return theme.warning
    return theme.danger
