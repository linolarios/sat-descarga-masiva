"""M6-DESKTOP-UI step 10: the panel's vocabulary is the port's, and the panel is inert.

`screens.js` speaks two wires: the screen name and the action. Both are closed sets that
`application/ports/desktop_screens.py` and `desktop/screen_map.py` already decide, so the
frontend must not be the third place that knows them. This module parses the shipped
JavaScript and compares it to the Python tables — the same guard `menu-actions.js` has
had since P1.1 — because a screen renamed on one side and not the other is a blank panel
in production and a green suite in development.

It also pins the negative half of step 10: with no screen open the panel must draw
nothing. That is what keeps the P0 and P1.1 reference frames byte-identical, so it is
asserted twice — once in the markup/CSS, once in the module's own defaults.
"""

from __future__ import annotations

import re

from sat_descarga_masiva.application.ports.desktop_screens import ScreenAction, ScreenName
from sat_descarga_masiva.desktop.runtime_assets import RUNTIME_ASSETS_DIR
from sat_descarga_masiva.desktop.screen_map import SCREEN_ACTIONS

_FRONTEND = RUNTIME_ASSETS_DIR


def _source(name: str) -> str:
    return (_FRONTEND / name).read_text(encoding="utf-8")


def _table(source: str, name: str) -> dict[str, str]:
    """Parse a flat `var NAME = { KEY: "value", ... };` object literal out of the source."""
    match = re.search(rf"var {name} = \{{(.*?)\}};", source, re.DOTALL)
    assert match is not None, name
    pairs = re.findall(r'(\w+):\s*"([^"]+)"', match.group(1))
    assert pairs, name
    return dict(pairs)


def test_the_key_to_screen_table_is_the_port_s_screens() -> None:
    parsed = _table(_source("screens.js"), "SCREENS")

    assert set(parsed.values()) == {screen.value for screen in ScreenName}
    assert set(parsed) == {"D", "P", "H", "V", "C", "A"}, "every screen has one menu key"


def test_the_action_table_is_the_one_screen_map_allows() -> None:
    parsed = _table(_source("screens.js"), "ACTIONS")

    expected = {screen: actions[0] for screen, actions in SCREEN_ACTIONS.items() if actions}
    assert parsed == expected
    assert "history" not in parsed, "opening a record is a query, not an action"


def test_the_screen_names_are_the_wire_names() -> None:
    """A screen is named for the activity, never for its key: the wire has no letters."""
    source = _source("screens.js")

    for screen in ScreenName:
        assert f'"{screen.value}"' in source
    for action in ScreenAction:
        assert f'"{action.value}"' in source


def test_the_panel_is_hidden_until_a_screen_opens() -> None:
    markup = _source("index.html")
    styles = _source("styles.css")

    assert 'id="screen"' in markup
    assert 'class="screen is-open"' not in markup, "the panel ships closed"
    assert "is-open" not in markup, "no rule of the panel may apply at load"
    assert "#screen { display: none; }" in styles
    assert "#screen.is-open" in styles


def test_the_module_ships_closed_and_asks_only_the_screen_methods() -> None:
    source = _source("screens.js")

    assert "var current = null;" in source, "there is no open screen at load"
    for method in ("screen_query", "screen_action", "get_progress"):
        assert f'"{method}"' in source
    for forbidden in ("activate_menu", "get_app_state", "shutdown"):
        assert forbidden not in source, forbidden


def test_the_keyboard_reaches_the_panel_before_the_menu() -> None:
    """One keyboard, one owner: `app.js` hands a key to an open screen and stops."""
    app = _source("app.js")

    assert "SatScreens.isOpen()" in app
    assert app.index("SatScreens.isOpen()") < app.index('if (k === "ArrowDown")')


def test_the_menu_opens_a_screen_only_for_a_handed_over_command() -> None:
    """`deferred` is the only answer that opens a panel, and `exit` still closes the window."""
    actions = _source("menu-actions.js")

    assert 'result.action === "deferred"' in actions
    assert "screens.open(key)" in actions
    assert 'result.action === "exit"' in actions
