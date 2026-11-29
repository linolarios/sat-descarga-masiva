"""M6-CLI-2: the non-animated rendering path is a reporter, not a widget (§7b).

§7b requires a static path for non-TTY output, CI, redirected logs and
``--no-animation``. This reporter is that path: it reports (unlike the Null, which
means "reporting is disabled") by writing stable lines to a stream the caller
owns.

The port's obligation is discharged here, in the adapter, and the tests hold it to
it: the engine keeps no defensive handler on purpose, so a stream that is closed,
broken or gone must be absorbed by the module that owns it — while a defect in
this module's own formatting still has to surface.
"""

from __future__ import annotations

import io

from sat_descarga_masiva.application.ports.progress import (
    Activity,
    ProgressReporter,
    UnitProgress,
)
from sat_descarga_masiva.cli.reporter import StaticProgressReporter


class _BrokenStream:
    """A stream that fails on the way out — redirect target gone, disk full."""

    def write(self, text: str) -> int:
        raise OSError("no space left on device")

    def flush(self) -> None:
        raise OSError("no space left on device")


class _FlushOnlyBrokenStream(io.StringIO):
    def flush(self) -> None:
        raise OSError("gone")


def _drive(reporter: ProgressReporter) -> None:
    reporter.waiting(Activity.CHECKING_CREDENTIALS)
    reporter.units_completed(UnitProgress(0, 2))
    reporter.units_completed(UnitProgress(1, 2))


def test_it_writes_one_stable_line_per_signal() -> None:
    buffer = io.StringIO()

    _drive(StaticProgressReporter(buffer))

    assert buffer.getvalue() == (
        "actividad: verificando credenciales\npaquetes: 0/2\npaquetes: 1/2\n"
    )


def test_it_is_a_reporter_at_runtime() -> None:
    # mypy only covers `src`; the protocol conformance is asserted where it is used.
    assert isinstance(StaticProgressReporter(io.StringIO()), ProgressReporter)


def test_the_unit_label_is_the_callers_choice() -> None:
    buffer = io.StringIO()

    StaticProgressReporter(buffer, unit_label="documentos").units_completed(UnitProgress(1, 2))

    assert buffer.getvalue() == "documentos: 1/2\n"


def test_the_same_signals_render_the_same_bytes() -> None:
    first, second = io.StringIO(), io.StringIO()

    _drive(StaticProgressReporter(first))
    _drive(StaticProgressReporter(second))

    assert first.getvalue() == second.getvalue()


def test_it_neither_deduplicates_nor_buffers() -> None:
    buffer = io.StringIO()
    reporter = StaticProgressReporter(buffer)

    reporter.units_completed(UnitProgress(1, 2))
    reporter.units_completed(UnitProgress(1, 2))

    assert buffer.getvalue().count("\n") == 2


def test_the_output_carries_no_terminal_control() -> None:
    buffer = io.StringIO()

    _drive(StaticProgressReporter(buffer))

    for forbidden in ("\x1b", "\r", "\t"):
        assert forbidden not in buffer.getvalue()


def test_a_broken_stream_never_reaches_the_run() -> None:
    # §7b: a reporting fault must not become an outcome of the run.
    StaticProgressReporter(_BrokenStream()).waiting(Activity.POLLING)


def test_a_closed_stream_never_reaches_the_run() -> None:
    buffer = io.StringIO()
    buffer.close()

    StaticProgressReporter(buffer).units_completed(UnitProgress(1, 1))


def test_a_broken_flush_never_reaches_the_run() -> None:
    StaticProgressReporter(_FlushOnlyBrokenStream()).waiting(Activity.POLLING)


def test_it_keeps_reporting_after_a_stream_failure() -> None:
    reporter = StaticProgressReporter(_BrokenStream())

    reporter.waiting(Activity.POLLING)
    reporter.units_completed(UnitProgress(1, 1))
