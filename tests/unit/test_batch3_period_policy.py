"""Batch 3: the shared month policy both download surfaces ask for (§7).

The CLI's ``_months`` used to be the only range walker; the desktop had none, so it could
only request one month an offered list happened to contain. These tests pin the promoted
policy: inclusive calendar months, oldest first, the current month allowed, a future month
refused, and a reversed range refused — judged against an injected ``today``, never a clock
read inside the policy.
"""

from __future__ import annotations

from datetime import date

import pytest

from sat_descarga_masiva.application.policies.periods import (
    Month,
    WindowError,
    download_window,
    months_between,
    months_in_window,
)
from sat_descarga_masiva.desktop.screen_map import InvalidScreenParamsError, window_of

TODAY = date(2026, 11, 28)


def _labels(months: tuple[Month, ...]) -> tuple[str, ...]:
    return tuple(month.value for month in months)


# --- inclusive month ranges --------------------------------------------------


def test_a_range_is_the_calendar_months_of_its_two_days() -> None:
    """15/01/2025 → 10/03/2025 is January, February and March — not the days between."""
    assert _labels(months_in_window(date(2025, 1, 15), date(2025, 3, 10))) == (
        "2025-01",
        "2025-02",
        "2025-03",
    )


def test_a_single_month_range_is_one_month() -> None:
    assert _labels(months_in_window(date(2025, 5, 2), date(2025, 5, 30))) == ("2025-05",)


def test_a_range_crosses_a_year_boundary_in_ascending_order() -> None:
    assert _labels(months_in_window(date(2024, 11, 20), date(2025, 2, 2))) == (
        "2024-11",
        "2024-12",
        "2025-01",
        "2025-02",
    )


def test_leap_february_is_one_month_not_two() -> None:
    assert _labels(months_in_window(date(2024, 2, 1), date(2024, 2, 29))) == ("2024-02",)


def test_months_are_oldest_first_even_when_the_range_is_one_month() -> None:
    assert months_between(Month(2025, 1), Month(2025, 1)) == (Month(2025, 1),)


# --- validation --------------------------------------------------------------


def test_a_reversed_range_is_refused() -> None:
    with pytest.raises(WindowError) as error:
        download_window(desde=date(2025, 3, 10), hasta=date(2025, 1, 15), today=TODAY)
    assert error.value.code == "reversed_range"


def test_a_future_month_is_refused_against_the_injected_clock() -> None:
    with pytest.raises(WindowError) as error:
        download_window(desde=date(2026, 12, 1), hasta=date(2027, 1, 31), today=TODAY)
    assert error.value.code == "future_period"


def test_the_current_calendar_month_is_allowed() -> None:
    months = download_window(desde=date(2026, 11, 1), hasta=date(2026, 11, 30), today=TODAY)
    assert _labels(months) == ("2026-11",)


def test_a_historical_month_is_allowed_for_a_taxpayer_with_no_runs_or_evidence() -> None:
    """The policy reads no repository and no disk: history is never restricted by them."""
    months = download_window(desde=date(2019, 7, 3), hasta=date(2019, 8, 1), today=TODAY)
    assert _labels(months) == ("2019-07", "2019-08")


def test_an_impossible_month_is_not_a_month() -> None:
    with pytest.raises(ValueError):
        Month(2025, 13)


# --- the wire window the screen parses --------------------------------------


def test_the_wire_window_is_two_dates_or_none() -> None:
    assert window_of(None, None) is None
    assert window_of("2025-01-15", "2025-03-10") == (date(2025, 1, 15), date(2025, 3, 10))


def test_a_half_specified_window_is_refused() -> None:
    with pytest.raises(InvalidScreenParamsError):
        window_of("2025-01-15", None)


def test_a_reversed_window_is_refused_at_the_wire_edge() -> None:
    with pytest.raises(InvalidScreenParamsError):
        window_of("2025-03-10", "2025-01-15")


@pytest.mark.parametrize("value", ["2025/01/15", "15-01-2025", "2025-1-5", ""])
def test_a_malformed_date_is_refused(value: str) -> None:
    with pytest.raises(InvalidScreenParamsError):
        window_of(value, "2025-03-10")


def test_an_impossible_calendar_date_is_refused() -> None:
    with pytest.raises(InvalidScreenParamsError):
        window_of("2025-02-30", "2025-03-10")
