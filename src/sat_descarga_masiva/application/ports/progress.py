"""ProgressReporter — the application's view of in-flight execution (§7b).

Presentation/operational signals only: not domain events, not fiscal facts, not
audit records, not a persistence contract (§7b).

Two verbs, because §7b distinguishes exactly two honest displays:

- ``waiting`` is the indeterminate case — work whose duration cannot be measured
  (SAT request submission, polling, credential checks). It names the activity and
  carries no ratio, so no bar can be invented from it.
- ``units_completed`` is the determinate case — a real total and the real units
  completed against it. Both numbers travel together, so "40%" without a real
  denominator cannot be expressed at all.

The activity vocabulary is closed to the three unmeasurable waits §7b names.
``QUOTA_WAIT``/``5011`` and ``NOT_FOUND``/``5004`` are terminal *results* carried
by the use case's return value, never in-flight activity: §7 forbids waiting
in-process for a quota reset, so there is nothing left to animate.

No widget, styling, glyph or UI copy belongs here — the ``cli/`` adapter chooses
the presentation from the shape of the fact it receives (§4 #6, §7b).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

__all__ = ["Activity", "ProgressReporter", "UnitProgress"]


class Activity(StrEnum):
    """The unmeasurable SAT waits a use case can be inside of (§7b).

    ``DOWNLOADING_PACKAGES`` and ``INGESTING`` are additions for the desktop's
    month/direction loop: both are real phases of a run (the engine is fetching a
    package, or the facade is storing/extracting it), and reporting them is what lets
    a window say *what* it is waiting on without inventing a percentage.
    """

    CHECKING_CREDENTIALS = "checking-credentials"
    SUBMITTING_REQUEST = "submitting-request"
    POLLING = "polling"
    DOWNLOADING_PACKAGES = "downloading-packages"
    INGESTING = "ingesting"


@dataclass(frozen=True)
class UnitProgress:
    """A real completed/total pair — the only shape a ratio may be built from."""

    completed: int
    total: int

    def __post_init__(self) -> None:
        if self.total < 1 or not 0 <= self.completed <= self.total:
            raise ValueError(
                f"progress needs a real total and completed units within it: "
                f"{self.completed}/{self.total}"
            )


@runtime_checkable
class ProgressReporter(Protocol):
    """Coarse in-flight notifications from a use case to whatever is listening.

    **An implementation is a passive observer** (§7b). Both methods are
    non-throwing and non-disruptive:

    - they never raise — a broken adapter is a defect in the adapter, not an
      outcome of the run, and the use case deliberately does not wrap these calls
      in defensive handlers;
    - they never influence the run's result, ordering, business decisions,
      retry/sleep policy, persisted data, or fiscal/accounting semantics, and the
      use case never branches on what was reported. Reporting may add observational overhead,
      but it must not alter application control-flow semantics;
    - they render or record only, writing within the presentation surface they
      own rather than into the run's data path (§7b console ownership).

    So the contract, not a `try`/`except` in the engine, is what keeps a reporting
    fault from becoming an accounting or fiscal event.

    ``runtime_checkable`` so a composition root can assert that whatever it was
    handed is a reporter at all; it checks the two verb names, not their
    signatures — the signatures are `src`'s job to get right.
    """

    def waiting(self, activity: Activity) -> None:
        """Report unmeasurable work in progress (§7b's indeterminate display). Must not raise."""

    def units_completed(self, progress: UnitProgress) -> None:
        """Report determinate progress against a real total. Must not raise."""
