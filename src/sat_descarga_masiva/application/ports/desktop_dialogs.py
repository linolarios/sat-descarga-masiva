"""The two native questions a screen may ask: "which folder?", "which file?" (§7, B5).

Choosing a folder or a file is a *native* dialog, not a form field, because the alternative —
typing an absolute path into a WebView input — would put a host path on the wire and let a typo
point a ledger at the wrong directory, or a FIEL at somebody else's certificate. The page asks
for a choice, the window opens the operating system's own picker, and what comes back is a
**path the application keeps**, never one the page sees: the configuration screen shows the
folder's *name* or the file's *name*, and the absolute path lives in the installation's
settings file (``composition/desktop.py``) or in the provider's pending selection.

Why ports and not calls into ``pywebview``: the toolkit belongs to the transport
(``desktop/host.py``), and the offline suite has no window at all. The composition root injects
:class:`NoDirectoryChooser` / :class:`NoFileChooser` when there is nothing to ask, and the
screen answers ``directory_unavailable`` / ``file_unavailable`` — an honest refusal, not a
crash.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

__all__ = [
    "DirectoryChoice",
    "DirectoryChooser",
    "DirectoryPick",
    "FileChoice",
    "FileChooser",
    "FilePick",
    "NoDirectoryChooser",
    "NoFileChooser",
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


class FileChoice(StrEnum):
    """The file picker's three answers, in the same three words as the folder picker."""

    CHOSEN = "chosen"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class FilePick:
    """One answer from the file picker. ``path`` is absolute and present only when ``CHOSEN``.

    Deliberately its own type rather than a reused ``DirectoryPick``: the two dialogs are
    different questions, and a type that says "directory" while holding a ``.cer`` would make
    every reader check the call site to know which it is.
    """

    state: FileChoice
    path: str | None = None

    def __post_init__(self) -> None:
        if (self.state is FileChoice.CHOSEN) != (self.path is not None):
            raise ValueError("a chosen file carries a path, and only a chosen one does")


@runtime_checkable
class FileChooser(Protocol):
    """Opens the platform's file picker once for one kind of file.

    ``purpose`` is a short identifier the screen names (``credential_certificate``,
    ``credential_private_key``) and ``extensions`` is what the dialog filters on. The adapter
    may ignore both; neither is a permission, and neither travels to the page.
    """

    def choose_file(self, *, purpose: str, extensions: tuple[str, ...] = ()) -> FilePick: ...


class NoFileChooser:
    """The launch with no window to open a file dialog on (dev server, tests, ``--demo``)."""

    def choose_file(self, *, purpose: str, extensions: tuple[str, ...] = ()) -> FilePick:
        return FilePick(state=FileChoice.UNAVAILABLE)
