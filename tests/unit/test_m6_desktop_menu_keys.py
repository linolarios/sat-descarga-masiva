"""M6-DESKTOP-P1.1: the frontend's key table and the adapter's mapping are one table.

P1.1 chose *JavaScript mapping* over projecting the menu keys into the wire, because
`state_to_wire` is pinned by a test that asserts its exact dict: projecting keys would
have been a contract change, and the contract is frozen for this milestone. The price
of that choice is a mapping written twice — once in `menu_map.py`, once in
`menu-actions.js` — and a mapping written twice is a drift waiting to happen.

So this module reads the *shipped* JavaScript literal and compares it to
`MENU_COMMANDS`. The scanner is proven before it is trusted: a drifted entry is
noticed, and a missing table is an error rather than a vacuous pass.
"""

from __future__ import annotations

import re

from sat_descarga_masiva.desktop.menu_map import EXIT_KEY, MENU_COMMANDS, MENU_KEYS
from sat_descarga_masiva.desktop.runtime_assets import RUNTIME_ASSETS_DIR

_FRONTEND = RUNTIME_ASSETS_DIR

#: The one literal in the frontend that names an application command.
_TABLE = re.compile(r"var COMMANDS = \{(?P<body>[^}]*)\};")
_ENTRY = re.compile(r'([A-Za-z]+):\s*"([^"]+)"')


def _table(source: str) -> dict[str, str]:
    match = _TABLE.search(source)
    assert match is not None, "menu-actions.js carries no COMMANDS table"
    entries = dict(_ENTRY.findall(match.group("body")))
    assert entries, "the COMMANDS table is empty"
    return entries


def _shipped() -> dict[str, str]:
    return _table((_FRONTEND / "menu-actions.js").read_text(encoding="utf-8"))


def test_the_scanner_notices_a_drifted_entry() -> None:
    source = (_FRONTEND / "menu-actions.js").read_text(encoding="utf-8")
    drifted = source.replace('D: "download_from_sat"', 'D: "download"')

    assert drifted != source
    assert _table(drifted)["D"] == "download"


def test_the_frontend_key_table_matches_the_adapter_mapping() -> None:
    adapter = {key: command.value for key, command in MENU_COMMANDS.items()}

    assert _shipped() == adapter


def test_the_frontend_key_table_covers_every_command_key() -> None:
    assert set(_shipped()) == set(MENU_KEYS) - {EXIT_KEY}


def test_the_exit_key_is_not_a_frontend_command() -> None:
    # `S` closes the window: the adapter answers `exit` and the application is never
    # asked. A key in this table would mean the frontend had invented a command.
    assert EXIT_KEY not in _shipped()
