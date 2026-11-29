"""Static or live output — a pure decision, resolved once (§7b).

§7b requires a non-animated path for *"non-TTY output, CI, redirected logs, and an
explicit ``--no-animation`` mode"*. Those four cases collapse into two facts: the
flag, and whether the stream is a terminal. This module is that collapse and nothing
else, so the rule is testable without a terminal and identical on every platform.

Precedence is deliberate: an explicit ``--no-animation`` wins over a real terminal,
because a user who asks for no motion on a TTY means it.

Nothing here reads ``TERM``, ``NO_COLOR`` or CI variables. Each would be an invented
rule, and in every one of those cases a non-interactive stdout already reports
``is_tty=False``.

CLI-2 ships no animation: :attr:`AnimationMode.LIVE` names the mode a later slice
will honour, once a renderer exists to honour it.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["AnimationMode", "resolve_animation_mode"]


class AnimationMode(StrEnum):
    """How this run may present itself — stable lines, or (later) live updates."""

    STATIC = "static"
    LIVE = "live"


def resolve_animation_mode(*, no_animation: bool, is_tty: bool) -> AnimationMode:
    """The one place the animation rule lives.

    ``LIVE`` requires both an interactive stream and the absence of an explicit
    opt-out; everything else is ``STATIC``.
    """
    if no_animation or not is_tty:
        return AnimationMode.STATIC
    return AnimationMode.LIVE
