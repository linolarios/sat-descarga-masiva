"""M6-CLI-3D: input is a line, and end of input is distinguishable from Enter (§7b).

The shell must be able to tell *the user pressed Enter on an empty line* (ask
again) from *nothing more will arrive* (exit cleanly). That is the only reason the
protocol returns ``None`` instead of ``""``, and it is the property these tests
exist to protect: a pipe, a closed stdin and a redirected file must all end the run
with ``0`` rather than spin.

Reading is deliberately one line at a time with no raw mode, so the tests drive a
string stream exactly as a terminal would.
"""

from __future__ import annotations

import io

from sat_descarga_masiva.cli.input import LineInput, StreamInput


def test_it_returns_one_line_at_a_time() -> None:
    source = StreamInput(io.StringIO("primera\nsegunda\n"))

    assert source.read() == "primera"
    assert source.read() == "segunda"


def test_it_strips_both_line_endings() -> None:
    source = StreamInput(io.StringIO("uno\nunix\r\nwindows\r\n"))

    assert [source.read(), source.read(), source.read()] == ["uno", "unix", "windows"]


def test_an_empty_line_is_not_end_of_input() -> None:
    source = StreamInput(io.StringIO("\n"))

    assert source.read() == ""
    assert source.read() is None


def test_end_of_input_is_none_and_stays_none() -> None:
    source = StreamInput(io.StringIO(""))

    assert source.read() is None
    assert source.read() is None


def test_an_unterminated_last_line_is_still_read() -> None:
    assert StreamInput(io.StringIO("s")).read() == "s"


def test_it_is_a_line_input_at_runtime() -> None:
    assert isinstance(StreamInput(io.StringIO("")), LineInput)
