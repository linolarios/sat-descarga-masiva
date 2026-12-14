"""Batch 3: one query-construction policy for the CLI and the desktop (§6, §7).

``query_for_month`` is the single place a month/direction unit's :class:`DownloadQuery` is
built. These tests pin the semantics both surfaces must send, and prove the CLI delegates
to the same function rather than keeping a second copy.
"""

from __future__ import annotations

from sat_descarga_masiva.application.policies.download import query_for_month
from sat_descarga_masiva.cli.descargar import _query
from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.model.value_objects import Period, Rfc

RFC = "AAA010101AAA"


def test_a_month_is_the_first_instant_through_the_last_second() -> None:
    query = query_for_month(year=2025, month=1, direction=Direction.EMITIDOS, rfc=RFC)

    assert (query.date_range.start.year, query.date_range.start.month) == (2025, 1)
    assert (query.date_range.start.day, query.date_range.start.hour) == (1, 0)
    assert (query.date_range.end.day, query.date_range.end.second) == (31, 59)


def test_a_leap_february_ends_on_the_twenty_ninth() -> None:
    query = query_for_month(year=2024, month=2, direction=Direction.RECIBIDOS, rfc=RFC)
    assert query.date_range.end.day == 29


def test_a_thirty_day_month_ends_on_the_thirtieth() -> None:
    query = query_for_month(year=2025, month=4, direction=Direction.EMITIDOS, rfc=RFC)
    assert query.date_range.end.day == 30


def test_the_query_carries_the_established_semantics() -> None:
    query = query_for_month(year=2025, month=3, direction=Direction.RECIBIDOS, rfc=RFC)

    assert query.service is ServiceType.CFDI
    assert query.request_type is RequestType.CFDI
    assert query.document_status is DocumentStatus.VIGENTE
    assert query.rfc_solicitante == Rfc(RFC)


def test_the_direction_is_explicit_and_never_defaulted() -> None:
    emitidos = query_for_month(year=2025, month=1, direction=Direction.EMITIDOS, rfc=RFC)
    recibidos = query_for_month(year=2025, month=1, direction=Direction.RECIBIDOS, rfc=RFC)

    assert emitidos.direction is Direction.EMITIDOS
    assert recibidos.direction is Direction.RECIBIDOS
    assert emitidos.direction is not recibidos.direction


def test_no_issuer_or_receiver_filter_is_added() -> None:
    """The direction decides the side; a filter would silently narrow the request."""
    query = query_for_month(year=2025, month=1, direction=Direction.EMITIDOS, rfc=RFC)
    assert query.rfc_emisor is None
    assert query.rfc_receptor is None


def test_the_cli_and_the_desktop_build_the_same_query() -> None:
    """``cli.descargar._query`` delegates to ``query_for_month``; it does not keep a copy."""
    cli_query = _query(Period("2025-03"), Direction.EMITIDOS, RFC)
    shared = query_for_month(year=2025, month=3, direction=Direction.EMITIDOS, rfc=RFC)
    assert cli_query == shared
