"""Menu key → application command: the one place the keyboard meets the port.

``desktop/index.html`` owns the labels, the order and the ``data-key`` letters;
this module owns what a letter *means*. Keeping the mapping here rather than in
the JavaScript means the browser never decides which application operation a
keypress is — it sends a key and the adapter decides — and it means the mapping is
unit-testable without a browser.

``S`` is not a command. AGENT.md §4 #6 keeps the engine out of presentation
concerns, and a window closing is exactly that: the decision says "exit requested"
and carries **no** command, so the application is never asked to shut a window.

The vocabulary is closed on purpose: an unknown key is a bug in the caller, not a
silent no-op, so it raises instead of returning ``None``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from sat_descarga_masiva.application.ports.desktop import AppCommand

__all__ = [
    "EXIT_KEY",
    "MENU_COMMANDS",
    "MENU_KEYS",
    "CommandRequest",
    "ExitRequest",
    "MenuDecision",
    "UnknownMenuKeyError",
    "decide",
]

#: Every key the surface ships, in the order the surface presents them.
MENU_KEYS: Final[tuple[str, ...]] = ("C", "A", "D", "P", "H", "V", "S")

#: The key that closes the window: desktop lifecycle, never an application command.
EXIT_KEY: Final[str] = "S"

#: The application commands the other keys stand for.
MENU_COMMANDS: Final[Mapping[str, AppCommand]] = {
    "D": AppCommand.DOWNLOAD,
    "P": AppCommand.PROCESS_PERIOD,
    "H": AppCommand.HISTORY,
    "V": AppCommand.VERIFY_SYSTEM,
    "C": AppCommand.CONFIGURE,
    "A": AppCommand.ACCOUNTS,
}


@dataclass(frozen=True)
class CommandRequest:
    """A keypress that names an application operation."""

    command: AppCommand


@dataclass(frozen=True)
class ExitRequest:
    """A keypress that closes the window. Deliberately fieldless: there is nothing to ask."""


#: A keypress resolves to exactly one of two things, so the caller cannot confuse them.
MenuDecision = CommandRequest | ExitRequest


class UnknownMenuKeyError(ValueError):
    """The caller sent a key the surface does not ship."""

    def __init__(self, key: object) -> None:
        super().__init__(f"unknown menu key {key!r}: the surface ships {list(MENU_KEYS)}")
        self.key = key


def normalize(key: object) -> str:
    """The canonical form of a key, or ``UnknownMenuKeyError``.

    ``app.js`` sends the row's ``data-key`` (upper case); a hand-written client may
    send lower case. Both mean the same key, so the adapter normalizes rather than
    rejecting a caller for its case — but it never guesses a key it does not ship.
    """
    if not isinstance(key, str):
        raise UnknownMenuKeyError(key)
    normalized = key.strip().upper()
    if normalized not in MENU_KEYS:
        raise UnknownMenuKeyError(key)
    return normalized


def decide(key: object) -> MenuDecision:
    """Resolve one keypress into a command request or an exit request."""
    normalized = normalize(key)
    if normalized == EXIT_KEY:
        return ExitRequest()
    return CommandRequest(MENU_COMMANDS[normalized])
