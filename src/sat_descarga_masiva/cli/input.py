"""Portable line input: stdin is read as lines, never as keystrokes (§7b).

The shell reads one line at a time and nothing else. No raw mode, no key
bindings, no arrow keys, no terminal capability detection: a line discipline is
the only input model that works the same over ssh, inside a container, through a
pipe and on Windows, and it keeps the CLI testable with a string stream.

End of input is ``None`` rather than ``""`` so the shell can tell *nothing more
will arrive* apart from *the user pressed Enter on an empty line*, and exit
cleanly instead of spinning.
"""

from __future__ import annotations

from typing import Protocol, TextIO, runtime_checkable

__all__ = ["LineInput", "StreamInput"]


@runtime_checkable
class LineInput(Protocol):
    """One line of user intent, or ``None`` when the stream is exhausted.

    ``runtime_checkable`` so a composition root can assert that what it was handed
    is an input at all, the same way it can for a reporter.
    """

    def read(self) -> str | None: ...


class StreamInput:
    """Reads one line at a time from a stream the caller owns."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def read(self) -> str | None:
        """The next line without its terminator, or ``None`` at end of input."""
        line = self._stream.readline()
        if line == "":
            return None
        return line.rstrip("\r\n")
