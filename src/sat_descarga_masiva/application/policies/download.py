"""Download acquisition policies (§6): versioned late-CFDI overlap, not a magic number.

Two things live here, both of them *policy* rather than plumbing:

- :func:`split_date_range`, §7's lossless halving of a logical range when SAT answers
  ``5003``;
- :func:`query_for_month`, the one construction of the query a month/direction unit
  runs. The CLI and the desktop both delegate to it, because they used to build it
  separately and the window silently sent ``RECIBIDOS`` only.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.value_objects import DateRange, Rfc

__all__ = [
    "IncrementalDownloadPolicy",
    "query_for_month",
    "split_date_range",
]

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


def query_for_month(*, year: int, month: int, direction: Direction, rfc: str) -> DownloadQuery:
    """One calendar month for one direction — the one query both surfaces build.

    ``DocumentStatus.VIGENTE`` is not a preference: an XML request cannot be scoped to
    cancelled comprobantes. SAT answers ``DocumentStatus.TODOS`` with código 301 ("No se
    permite la descarga de xml que se encuentren cancelados"), because a cancelled CFDI
    is only deliverable as Metadata, never as XML.

    The range is the whole month: first instant through the last second, exactly as the
    CLI has always sent it. The RFC is only the applicant — no ``rfc_emisor`` or
    ``rfc_receptor`` filter is set, because the direction decides the side and adding a
    filter would silently narrow a request the user did not narrow.
    """
    last_day = calendar.monthrange(year, month)[1]
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=direction,
        request_type=RequestType.CFDI,
        date_range=DateRange(
            datetime(year, month, 1),
            datetime(year, month, last_day, 23, 59, 59),
        ),
        rfc_solicitante=Rfc(rfc),
        document_status=DocumentStatus.VIGENTE,
    )
