"""Download acquisition policies (§6): versioned late-CFDI overlap, not a magic number."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from sat_descarga_masiva.domain.model.value_objects import DateRange

# SAT receives both bounds at one-second resolution and matches them inclusively
# ("igual o mayor" / "igual o menor"), so a lossless split must hand the left
# child the LAST whole second of its final day and the right child the FIRST
# second of the following day.
_LAST_SECOND = time(23, 59, 59)

# One calendar day is the floor: a single day cannot be halved into two days.
_MIN_SPLITTABLE_DAYS = 2


def split_date_range(date_range: DateRange) -> tuple[DateRange, DateRange] | None:
    """Halve a logical range on a calendar-day boundary, or ``None`` at the floor.

    Returns two children whose union is exactly the parent: the outer bounds are
    the parent's own, the children share no instant, and both are strictly
    smaller than the parent, so repeated splitting terminates on single days
    without any recursion-depth constant (§7).

    ``None`` means the range is already one calendar day: SAT's ``5003`` cannot
    be resolved by splitting further, so the caller must report it non-clean.
    """
    days = (date_range.end.date() - date_range.start.date()).days + 1
    if days < _MIN_SPLITTABLE_DAYS:
        return None
    midpoint = date_range.start.date() + timedelta(days=(days - 1) // 2)
    return (
        DateRange(date_range.start, datetime.combine(midpoint, _LAST_SECOND)),
        DateRange(datetime.combine(midpoint + timedelta(days=1), time.min), date_range.end),
    )


@dataclass(frozen=True)
class IncrementalDownloadPolicy:
    """How much time before the last known good boundary is re-queried."""

    overlap: timedelta
    policy_version: int

    def __post_init__(self) -> None:
        if self.overlap < timedelta(0):
            raise ValueError("overlap must not be negative")
