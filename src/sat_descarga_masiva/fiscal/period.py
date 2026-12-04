"""The calendar date a document is dated by, and the month it names (§8a, §7).

One rule, in one place, because two callers depend on it agreeing with itself:

- ``fiscal/parse`` dates a ``FiscalDocument`` by the header ``Fecha`` (:func:`header_date`),
  which is what §8a/fiscal-document-fecha calls the date a journal entry takes;
- a Process run selects the documents of the requested month by the same date
  (:func:`fiscal_month`), so a document cannot be booked in one month and filtered by another.

The *written* calendar date is taken, never a UTC instant: a CFDI's offset is the emission's
own, so normalizing to UTC could move a document into another period — the one thing a
period filter must not do. An absent or malformed value is ``None``: no date is invented here,
and an undatable document is a review case downstream
(§8/posting-eligibility-gate), never "today" and never silently dropped.
"""

from __future__ import annotations

from datetime import date, datetime

__all__ = ["fiscal_month", "header_date"]


def header_date(value: str | None) -> date | None:
    """The header ``Fecha`` as the calendar date a journal entry is dated by."""
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        return None


def fiscal_month(value: date) -> str:
    """The ``YYYY-MM`` period a calendar date falls in — the shape §7 and §9 speak."""
    return f"{value.year:04d}-{value.month:02d}"
