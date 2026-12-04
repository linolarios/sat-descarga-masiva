"""The one native question a screen may ask: "which folder?" (§7, B5).

Choosing the data root is a *native* dialog, not a form field, because the alternative — typing
an absolute path into a WebView input — would put a host path on the wire and let a typo point a
ledger at the wrong directory. The page asks for a choice, the window opens the operating
system's own folder picker, and what comes back is a **path the application keeps**, never one
the page sees: the configuration screen shows the folder's *name*, and the absolute path lives in
the installation's settings file (``composition/desktop.py``).

Why a port and not a call into ``pywebview``: the toolkit belongs to the transport
(``desktop/host.py``), and the offline suite has no window at all. The composition root injects a
:class:`NoDirectoryChooser` when there is nothing to ask, and the screen answers
``directory_unavailable`` — an honest refusal, not a crash.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

__all__ = [
    "DirectoryChoice",
    "DirectoryChooser",
    "DirectoryPick",
    "NoDirectoryChooser",
]


class DirectoryChoice(StrEnum):
    """What the window answered: a folder, nothing, or "this launch cannot ask"."""

    CHOSEN = "chosen"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class DirectoryPick:
    """One answer from the picker. ``path`` is absolute and present only when ``CHOSEN``."""

    state: DirectoryChoice
    path: str | None = None

    def __post_init__(self) -> None:
        if (self.state is DirectoryChoice.CHOSEN) != (self.path is not None):
            raise ValueError("a chosen directory carries a path, and only a chosen one does")


@runtime_checkable
class DirectoryChooser(Protocol):
    """Opens the platform's folder picker once and answers what the person selected."""

    def choose(self, *, purpose: str) -> DirectoryPick: ...


class NoDirectoryChooser:
    """The launch with no window to open a dialog on (dev server, tests, ``--demo``)."""

    def choose(self, *, purpose: str) -> DirectoryPick:
        return DirectoryPick(state=DirectoryChoice.UNAVAILABLE)
