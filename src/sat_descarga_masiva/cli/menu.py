"""The menu catalogue: every action the CLI declares, and which ones are real (§7b).

One place decides what exists. A screen renders this catalogue and a shell resolves
a key against it, so neither can offer an action the other does not know: adding a
row is the only way to add an option, and a row without a command cannot dispatch.

Two properties are deliberate:

- **Declared is not available.** ``Action.command is None`` means the option is
  announced and disabled — §7b's ``PRÓXIMAMENTE``. It is the same row, not a
  second list, so nothing can drift between "what the menu shows" and "what the
  menu accepts".
- **``Salir`` is the only enabled action.** Everything else waits for the slice
  that builds its flow (CLI-4 owns the download). No placeholder command exists,
  because a command with no handler would be a button that lies.

Resolution is case-insensitive and whitespace-stripped, and it returns ``None``
rather than raising: an unknown key is a typo to re-prompt, not an error to report.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

__all__ = [
    "MENU_ACTIONS",
    "Action",
    "Command",
    "declared_keys",
    "deferred_actions",
    "enabled_actions",
    "resolve",
]


class Command(StrEnum):
    """The operations the CLI can dispatch. A member exists only when wired."""

    EXIT = "exit"
    DOWNLOAD = "download"
    PROCESS = "process"
    HISTORY = "history"
    REVIEW = "review"
    EXPORTS = "exports"
    SETTINGS = "settings"
    HEALTH = "health"


@dataclass(frozen=True)
class Action:
    """One row of the menu: the key a user may type, its copy, and its command."""

    key: str
    label: str
    command: Command | None

    @property
    def available(self) -> bool:
        """Whether typing this key does something today (``Salir`` is the only one)."""
        return self.command is not None


MENU_ACTIONS: Final[tuple[Action, ...]] = (
    Action("s", "Salir", Command.EXIT),
    Action("d", "Descargar CFDI", None),
    Action("p", "Procesar CFDI", None),
    Action("h", "Historial de descargas", None),
    Action("r", "Revisar documentos", None),
    Action("e", "Exportaciones", None),
    Action("c", "Configuración", None),
    Action("v", "Verificar sistema", None),
)
"""The catalogue, in display order. Exactly one row is enabled in CLI-3."""


def enabled_actions(actions: Sequence[Action] = MENU_ACTIONS) -> tuple[Action, ...]:
    """The rows a key may dispatch — order preserved from the catalogue."""
    return tuple(action for action in actions if action.available)


def deferred_actions(actions: Sequence[Action] = MENU_ACTIONS) -> tuple[Action, ...]:
    """The rows shown under ``PRÓXIMAMENTE``: announced, disabled, no key shown."""
    return tuple(action for action in actions if not action.available)


def declared_keys(actions: Sequence[Action] = MENU_ACTIONS) -> tuple[str, ...]:
    """Every key the catalogue declares, enabled or not — for tests and help text."""
    return tuple(action.key for action in actions)


def resolve(key: str, actions: Sequence[Action] = MENU_ACTIONS) -> Action | None:
    """The action ``key`` names, or ``None`` when the catalogue does not declare it.

    Case and surrounding whitespace are forgiven; anything else is unknown. A
    deferred row resolves too — the shell must be able to say *why* it did nothing.
    """
    normalized = key.strip().lower()
    for action in actions:
        if action.key == normalized:
            return action
    return None
