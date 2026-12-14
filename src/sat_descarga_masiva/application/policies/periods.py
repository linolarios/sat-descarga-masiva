"""Calendar-month policy shared by every download surface (§7).

The CLI's ``_months`` used to own the only month-range walker, and the desktop screen
had none at all — it could only request one month that an offered list happened to
contain. That made the two surfaces disagree about *which* months a date range means.
This module is the one answer both ask for.

The rule is the one the CLI already had, promoted out of presentation:

- a range is **inclusive** of both ends, in **calendar months** — only the month of the
  first date and the month of the last date matter, not the days;
- months are returned **oldest first**, so a rerun issues the same queries in the same
  order;
- a reversed range is a typo, and a range whose last month is after the current calendar
  month cannot be answered by SAT yet.

Nothing here reads a clock or a disk: the caller passes ``today`` explicitly, so the
policy is pure and a test can pin the calendar it is judged against. That is also why
the value object is :class:`Month` and not the domain's ``Period`` or the desktop port's
``Period``: this policy needs primitive year/month arithmetic and must not depend on two
competing period representations.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

__all__ = [
    "Month",
    "WindowError",
    "download_window",
    "months_between",
    "months_in_window",
]

_DECEMBER = 12
"""The only calendar fact this walker needs: the year rolls over after month 12."""


@dataclass(frozen=True, order=True)
class Month:
    """One calendar month as two integers — the primitive the policy works in."""

    year: int
    month: int

    def __post_init__(self) -> None:
        if not 1 <= self.month <= _DECEMBER:
            raise ValueError(f"month {self.month} is not a calendar month")
        if self.year < 1:
            raise ValueError(f"year {self.year} is not a calendar year")

    @property
    def value(self) -> str:
        """The ``YYYY-MM`` label §7 and the CLI both write."""
        return f"{self.year:04d}-{self.month:02d}"


class WindowError(ValueError):
    """A requested date range cannot be turned into months.

    ``code`` is a stable reason code — never a sentence — so a presentation layer can
    write the words itself and a wire refusal stays machine-readable.
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


def months_between(start: Month, end: Month) -> tuple[Month, ...]:
    """Every calendar month from ``start`` to ``end`` inclusive, oldest first."""
    if start > end:
        raise WindowError("reversed_range", f"{start.value} is later than {end.value}")
    months: list[Month] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(Month(year, month))
        year, month = (year + 1, 1) if month == _DECEMBER else (year, month + 1)
    return tuple(months)


def months_in_window(start: date, end: date) -> tuple[Month, ...]:
    """The calendar months the two dates fall in, inclusive, oldest first.

    The days are deliberately ignored: ``2025-01-15 → 2025-03-10`` means the three
    months January, February and March, and each SAT query covers its whole month.
    """
    return months_between(Month(start.year, start.month), Month(end.year, end.month))


def download_window(*, desde: date, hasta: date, today: date) -> tuple[Month, ...]:
    """Validate an inclusive date range and answer the months to request.

    Rejections mirror the agreed rules exactly:

    - a range that ends before it starts is ``reversed_range``;
    - a range whose last calendar month is **after** the current month is
      ``future_period`` — SAT has nothing to download there yet.

    Historical months and the current calendar month are always allowed. A taxpayer's
    existing runs or evidence never restrict what history may be requested: this policy
    reads neither.
    """
    if desde > hasta:
        raise WindowError(
            "reversed_range", f"{desde.isoformat()} is later than {hasta.isoformat()}"
        )
    months = months_in_window(desde, hasta)
    if months[-1] > Month(today.year, today.month):
        raise WindowError(
            "future_period",
            f"{months[-1].value} is after the current month {today.year:04d}-{today.month:02d}",
        )
    return months
