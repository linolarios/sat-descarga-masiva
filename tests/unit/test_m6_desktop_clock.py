"""M6-DESKTOP-UI (B8): the header stamp is one module, and it is the only clock.

P0 shipped the date and the time as static text, and a boundary guard forbade every
shipped script from naming ``Date`` at all. That was the right rule for a design mock
and the wrong rule for a window: a person who leaves the application open deserves to
see the real minute. So the rule is not lifted, it is *localized* — one module owns the
clock, three modes say whose time it is, and every other script still may not read it.

- ``none`` — the ``file://`` snapshot: no DOM write and no timer, so the P0 frame stays
  byte-identical even with the clock present.
- ``frozen`` — the pinned design instant (``SÁB 28 NOV 2026`` / ``10:24``), which is
  what every browser gate photographs.
- ``live`` — the local wall clock, re-armed with a *chained* ``setTimeout`` to the next
  minute boundary. ``setInterval`` would drift and would keep firing while the window is
  hidden, so it is never used.

es-MX formatting is a table, not ``toLocale*``: the locale of a process is not a
promise the application can keep (the test harness, the container and the user's shell
all disagree), and a locale call inside a renderer is a hidden dependency.
"""

from __future__ import annotations

import pytest

from sat_descarga_masiva.desktop.runtime_assets import RUNTIME_ASSETS, RUNTIME_ASSETS_DIR

#: The shipped scripts, as package data: the same directory a wheel and a frozen build carry.
_FRONTEND = RUNTIME_ASSETS_DIR

#: Every JavaScript file the surface actually ships. `transport-config.js` is generated
#: at launch, so its repo copy is the static default and carries no logic either.
_SHIPPED = tuple(name for name in RUNTIME_ASSETS if name.endswith(".js"))

#: The one module allowed to read the time.
_CLOCK = "clock.js"


def _source(name: str) -> str:
    return (_FRONTEND / name).read_text(encoding="utf-8")


# --- the module exists, ships, and is loaded ---------------------------------


def test_the_clock_ships_and_is_staged() -> None:
    assert _CLOCK in RUNTIME_ASSETS
    assert (_FRONTEND / _CLOCK).is_file()


def test_the_markup_loads_the_clock_after_the_transport() -> None:
    """The clock reads its mode from the transport config, so that must exist first."""
    markup = _source("index.html")

    assert '<script src="clock.js"></script>' in markup
    assert markup.index("transport-config.js") < markup.index("clock.js")
    assert markup.index("clock.js") < markup.index("render.js")


def test_the_markup_still_carries_the_design_instant() -> None:
    """A static snapshot is never repainted: the P0 header is markup, not a render."""
    markup = _source("index.html")

    assert "SÁB 28 NOV 2026" in markup
    assert "10:24" in markup


# --- the rule: one clock, and only one ---------------------------------------


def test_the_clock_is_the_only_shipped_script_that_reads_the_time() -> None:
    others = [name for name in _SHIPPED if name != _CLOCK]

    for name in others:
        source = _source(name)
        for token in ("new Date", "Date.now", "Date("):
            assert token not in source, (name, token)


def test_the_clock_is_the_only_writer_of_the_header_stamp() -> None:
    """A second writer could disagree with the first; the stamp has one owner."""
    others = [name for name in _SHIPPED if name != _CLOCK]

    for name in others:
        source = _source(name)
        assert ".hdr-date" not in source, name
        assert ".hdr-time" not in source, name


def test_no_shipped_script_uses_set_interval_or_a_locale_api() -> None:
    for name in _SHIPPED:
        source = _source(name)
        for token in ("setInterval", "toLocaleTimeString", "toLocaleDateString"):
            assert token not in source, (name, token)


# --- what the module itself has to look like ---------------------------------


@pytest.mark.parametrize("mode", ["none", "frozen", "live"])
def test_every_clock_mode_is_named_explicitly(mode: str) -> None:
    """Three modes, chosen by the launcher: a mode this build invented is not one."""
    assert f'"{mode}"' in _source(_CLOCK)


def test_the_live_clock_re_arms_with_a_chained_timeout() -> None:
    source = _source(_CLOCK)

    assert "setTimeout" in source
    assert "setInterval" not in source


@pytest.mark.parametrize(
    "table",
    [
        '"DOM", "LUN", "MAR", "MIÉ", "JUE", "VIE", "SÁB"',
        '"ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC"',
    ],
)
def test_the_es_mx_tables_are_literal_and_upper_case(table: str) -> None:
    assert table in _source(_CLOCK)


def test_the_clock_writes_both_halves_of_the_stamp() -> None:
    source = _source(_CLOCK)

    assert ".hdr-date" in source
    assert ".hdr-time" in source
