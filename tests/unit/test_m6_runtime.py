"""CLI-4D: the two process adapters the application ports were missing (§3).

`Clock` and `Sleeper` existed only as protocols — the live acceptance test wrote its
own `RealClock`/`_Sleeper` locally, which is why the production graph could not be
assembled at all. These are the smallest possible implementations: no retry policy,
no scheduler, no backoff. Those live in `application.policies`, and duplicating them
here would give the engine a second opinion about when to wait.

The engine clock is deliberately *not* `cli.clock.local_now`: that one stamps a
screen header and must never reach a retry, a quota wait or a persisted timestamp.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from sat_descarga_masiva.domain.errors import OperationCancelledError
from sat_descarga_masiva.infrastructure.runtime import SystemClock, ThreadSleeper


def test_the_system_clock_reports_an_aware_utc_instant() -> None:
    # An aware instant needs no second lookup of the process timezone to be
    # compared or formatted, so two recorders can never disagree about which day
    # "now" was.
    now = SystemClock().now()

    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_the_system_clock_reports_the_real_time() -> None:
    before = datetime.now(UTC)
    now = SystemClock().now()
    after = datetime.now(UTC)

    assert before <= now <= after


def test_the_sleeper_waits_for_the_duration_it_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)

    ThreadSleeper().sleep(timedelta(seconds=2.5))

    assert slept == [2.5]  # seconds, not milliseconds, and no rounding


def test_the_sleeper_does_not_wait_twice_for_one_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[float] = []
    monkeypatch.setattr(time, "sleep", calls.append)

    ThreadSleeper().sleep(timedelta(seconds=1))

    assert len(calls) == 1


def test_a_closing_launch_cuts_a_wait_short_instead_of_holding_the_process() -> None:
    # The download worker polls SAT for up to an hour. When the window closes the wait must
    # end at once, or the process stays alive behind a window that is already gone.
    stop = threading.Event()
    stop.set()
    started = time.monotonic()

    with pytest.raises(OperationCancelledError):
        ThreadSleeper(stop).sleep(timedelta(minutes=30))

    assert time.monotonic() - started < 5


def test_a_sleeper_whose_launch_is_still_open_waits_the_whole_duration() -> None:
    stop = threading.Event()
    started = time.monotonic()

    ThreadSleeper(stop).sleep(timedelta(seconds=0.05))

    assert time.monotonic() - started >= 0.04
