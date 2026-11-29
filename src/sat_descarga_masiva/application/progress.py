"""Sanctioned no-op implementations of application ports.

``NullProgressReporter`` is §7b's Null: the composition root supplies it when
reporting is genuinely disabled (headless/internal runs), the same pattern as
§10's ``NullAnomalyDetector``. Non-interactive *rendering* is a different thing —
that is the CLI's static path, which does report — so this reporter never stands
in for "the user cannot see animation".
"""

from __future__ import annotations

from sat_descarga_masiva.application.ports.progress import Activity, UnitProgress

__all__ = ["NullProgressReporter"]


class NullProgressReporter:
    """Drops every signal: reporting is disabled, so nothing observes the run.

    Trivially satisfies the passive-observer contract of ``ProgressReporter``: no
    stream, no allocation, no state and no exception path, so there is nothing it
    could fail at and nothing it could perturb (§7b).
    """

    def waiting(self, activity: Activity) -> None:
        """Drop the signal. Cannot raise."""

    def units_completed(self, progress: UnitProgress) -> None:
        """Drop the signal. Cannot raise."""
