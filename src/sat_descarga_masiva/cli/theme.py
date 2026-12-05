"""Semantic presentation choices, decided once and injected everywhere (§7b).

§7b keeps every styling decision in the `cli/` adapter. This module is the *only*
place in the package that names a colour, a box or a glyph, so a screen cannot
quietly invent its own look and a theme change is a one-file change. Everything
downstream receives a :class:`Theme` value; nothing downstream branches on a
colour name.

Two properties are structural rather than stylistic:

- **Semantic names, not colours.** A screen asks for ``theme.danger``, never for
  ``"red"``: the same value must be reachable when colour is unavailable, and a
  caller cannot decide that one failure is redder than another.
- **Degradation is explicit.** A terminal without colour support yields a theme
  whose styles are empty strings, and a stream without Unicode support yields
  ASCII boxes and glyphs. Nothing is emulated, nothing is dropped: the layout is
  identical and only the alphabet changes.

No environment variable is read here (no ``NO_COLOR``, no ``TERM``). The console
already answers both questions — ``color_system is None`` and its encoding — so
inventing a second rule would only let the two disagree.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from rich.box import ASCII, SQUARE, Box
from rich.console import Console

__all__ = ["Theme", "console_supports_unicode", "default_theme"]

_UNICODE_PROBE: Final = "›"
"""One glyph the theme actually uses, for the encoding probe."""

_PALETTE: Final[dict[str, str]] = {
    "title": "bold cyan",
    "accent": "cyan",
    "muted": "grey58",
    "success": "bold green",
    "warning": "bold yellow",
    "danger": "bold red",
}
"""Every colour the CLI may use, by semantic role. Nothing else names one."""

_UNICODE_GLYPHS: Final[dict[str, str]] = {
    "prompt": "›",
    "bullet": "•",
}
_ASCII_GLYPHS: Final[dict[str, str]] = {
    "prompt": ">",
    "bullet": "*",
}


@dataclass(frozen=True)
class Theme:
    """An immutable set of presentation choices: colours, box, glyphs.

    The style fields default to empty strings so a caller can build a colourless
    theme without colour names leaking into the call site; :func:`default_theme`
    is the supported constructor and the one the composition root uses.
    """

    unicode: bool
    box: Box
    title: str = ""
    accent: str = ""
    muted: str = ""
    success: str = ""
    warning: str = ""
    danger: str = ""
    prompt: str = ">"
    bullet: str = "*"

    @property
    def styled(self) -> bool:
        """Whether any role carries a style — i.e. the terminal can show colour."""
        return any((self.title, self.accent, self.muted, self.success, self.warning, self.danger))


def default_theme(*, color_system: str | None, unicode: bool) -> Theme:
    """The one theme the CLI ships, from the two facts a console can report.

    ``color_system`` is whatever the console reports as its colour capability, and
    ``None`` when it can render no colour at all; only its presence is read, never
    its value. ``unicode`` is the caller's judgement about the output encoding. Both
    are passed in rather than read here, so a test can pin them and a future
    ``--no-color`` flag would be a comprehension change, not a rewrite.
    """
    styles = _PALETTE if color_system is not None else dict.fromkeys(_PALETTE, "")
    glyphs = _UNICODE_GLYPHS if unicode else _ASCII_GLYPHS
    return Theme(
        unicode=unicode,
        box=SQUARE if unicode else ASCII,
        title=styles["title"],
        accent=styles["accent"],
        muted=styles["muted"],
        success=styles["success"],
        warning=styles["warning"],
        danger=styles["danger"],
        prompt=glyphs["prompt"],
        bullet=glyphs["bullet"],
    )


def console_supports_unicode(console: Console) -> bool:
    """Whether the console's stream can encode the theme's glyphs.

    The console already knows its own stream and encoding, so this asks it rather than
    reading ``sys.stdout`` — the one place the CLI is allowed to open a surface keeps
    that knowledge. A stream with no usable ``encoding`` is treated as capable: the
    alternative is guessing "no" and drawing ASCII on a terminal that could have shown
    the real glyphs.
    """
    encoding = getattr(console.file, "encoding", None)
    if not isinstance(encoding, str) or not encoding:
        return True
    try:
        _UNICODE_PROBE.encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True
