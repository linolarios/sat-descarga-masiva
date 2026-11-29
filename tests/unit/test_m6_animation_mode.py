"""M6-CLI-2: when may M6 animate at all — and the answer is a pure decision (§7b).

§7b requires a non-animated path for non-TTY output, CI, redirected logs and an
explicit ``--no-animation`` flag. The rule is a function of two booleans, so the
same answer is produced on every platform and no test needs a terminal to check
it.

CLI-2 ships no animation: ``LIVE`` names the mode a later slice will honour, and
this module deliberately reads no environment. ``TERM``/``NO_COLOR``/CI sniffing
would each be an invented rule; a non-interactive stdout already reports
``is_tty=False`` in every one of those cases.
"""

from __future__ import annotations

import pytest

from sat_descarga_masiva.cli.animation import AnimationMode, resolve_animation_mode


@pytest.mark.parametrize(
    ("no_animation", "is_tty", "expected"),
    [
        # An explicit flag wins over a real terminal: the user asked for no motion.
        (True, True, AnimationMode.STATIC),
        (True, False, AnimationMode.STATIC),
        # Non-TTY covers CI and redirected logs alike.
        (False, False, AnimationMode.STATIC),
        # Only an interactive console is allowed to animate, and only on request.
        (False, True, AnimationMode.LIVE),
    ],
)
def test_the_decision_table(no_animation: bool, is_tty: bool, expected: AnimationMode) -> None:
    assert resolve_animation_mode(no_animation=no_animation, is_tty=is_tty) is expected


def test_the_mode_vocabulary_is_static_then_live() -> None:
    assert [mode.value for mode in AnimationMode] == ["static", "live"]


def test_static_is_the_default_when_nothing_is_known() -> None:
    # A caller that has not resolved a TTY must not accidentally animate.
    assert resolve_animation_mode(no_animation=False, is_tty=False) is AnimationMode.STATIC
