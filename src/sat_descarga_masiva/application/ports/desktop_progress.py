"""The menu's view of a running operation: a snapshot, polled, never pushed.

The CLI draws progress by being *called* (``ProgressReporter``); a web page cannot be
called, so the same facts have to be readable. This port is that read side, and it is
deliberately tiny: one immutable snapshot, taken at one instant, of one operation.

Why a snapshot and not an event stream: a poller that missed an event would show a
progress bar that never finishes, and a page that reloaded would show nothing at all.
A snapshot is idempotent — asking twice is free, and the last answer always describes
the whole truth about the operation, including its terminal state.

The two shapes stay separate here exactly as they are in ``ProgressReporter``: an
indeterminate step carries an ``activity`` and no ratio; a determinate step carries a
real ``completed``/``total`` pair. A percentage cannot be expressed, so it cannot be
invented.

``operation`` names what is running (``download``/``process``) so a page can tell whose
progress it is looking at; ``sequence`` increases with every update, which lets a
client discard a snapshot older than the one it already drew without ever comparing
wall-clock times.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

__all__ = ["OperationReport", "ProgressChannel", "ProgressSnapshot", "StageCount"]


@dataclass(frozen=True)
class ProgressSnapshot:
    """One instant of one operation, in the port's own terms.

    ``running`` is the only lifecycle flag: a client polls until it is ``False`` and
    then reads the result, so no second "finished" state can disagree with it.
    """

    operation: str | None
    running: bool
    activity: str | None = None
    completed: int | None = None
    total: int | None = None
    sequence: int = 0

    def __post_init__(self) -> None:
        if (self.completed is None) != (self.total is None):
            raise ValueError("a determinate step carries a real total and completed pair")
        usable = self.total is None or (
            self.total >= 1 and 0 <= (self.completed or 0) <= self.total
        )
        if not usable:
            raise ValueError("progress needs a real total and completed units within it")


@dataclass(frozen=True)
class StageCount:
    """One stage's counters, as the run persisted them (§7's ``per_stage{counts}``).

    A stage name and integers, never a sentence: the page composes the words, and this port
    cannot invent a count it was not given. The tuple keeps the stage's own key order, so a
    stage that reports ``parsed`` before ``quarantined`` reads that way on screen too.

    ``message`` is the stage's own short conclusion when its counters alone would be ambiguous —
    §9's DIOT stage uses it for the outcome value (``no_operations``, ``not_obligated``, …), so
    ``files=0`` is never the only thing a page can say. It is the stage's persisted value, not a
    sentence this port wrote.
    """

    stage: str
    counts: tuple[tuple[str, int], ...] = ()
    message: str | None = None


@dataclass(frozen=True)
class OperationReport:
    """What an operation produced, once it is no longer running.

    ``detail`` is a code, never an exception's text: the four wire codes and the
    operation's own reason codes are the whole vocabulary a page may see.

    ``status``/``failed_stage``/``stages`` are the run's own facts, copied verbatim — a
    ``PipelineRun`` status value, the stage the run failed at, and each stage's counters. They
    live here rather than behind a second read because a page must be able to explain the run it
    just watched without re-deriving the application's model.
    """

    operation: str
    accepted: bool
    finished: bool
    packages: int = 0
    documents: int = 0
    detail: str | None = None
    status: str | None = None
    failed_stage: str | None = None
    stages: tuple[StageCount, ...] = ()
    #: The report files this run wrote, by *name* only (§11 M4's ``<Cliente>_<AAAAMM>.xlsx``,
    #: §9's ``<Cliente>_DIOT_<AAAAMM>.txt``). A name, never a host path: where a file lives is
    #: the launch's business, and a page that was handed a machine path would be a page that
    #: could print one.
    outputs: tuple[str, ...] = ()


@runtime_checkable
class ProgressChannel(Protocol):
    """The read side of a running operation. Nothing here may start or stop work."""

    def snapshot(self) -> ProgressSnapshot: ...

    @property
    def report(self) -> OperationReport | None:
        """The terminal report once the operation has finished, else ``None``."""
