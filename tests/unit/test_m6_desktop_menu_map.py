"""M6-DESKTOP-P1: the keyboard's meaning is decided once, in Python.

``desktop/index.html`` owns the labels, the order and the ``data-key`` letters;
``menu_map`` owns what a letter means. Keeping the mapping out of JavaScript is what
stops the browser from deciding which application operation a keypress is, and it
makes the mapping testable without a browser.

``S`` resolves to an **exit request with no command**: closing a window is desktop
lifecycle, and an application asked to "exit" would be modelling something that is
not its business (§4 #6). The check that the keys here are the keys the page prints
is the one that keeps this table from drifting away from the markup.
"""

from __future__ import annotations

import re

import pytest

from sat_descarga_masiva.application.ports.desktop import AppCommand
from sat_descarga_masiva.desktop import menu_map
from sat_descarga_masiva.desktop.runtime_assets import RUNTIME_ASSETS_DIR

_DESKTOP = RUNTIME_ASSETS_DIR


def _data_keys() -> tuple[str, ...]:
    """The ``data-key`` letters the shipped markup actually prints, in order."""
    markup = (_DESKTOP / "index.html").read_text(encoding="utf-8")
    return tuple(re.findall(r'data-key="([^"]+)"', markup))


def test_the_keys_are_the_ones_the_page_prints() -> None:
    # One source of truth for the letters; this is the test that enforces it.
    assert _data_keys() == menu_map.MENU_KEYS


def test_every_key_except_exit_names_a_command() -> None:
    assert set(menu_map.MENU_COMMANDS) == set(menu_map.MENU_KEYS) - {menu_map.EXIT_KEY}


@pytest.mark.parametrize(
    ("key", "command"),
    [
        ("D", AppCommand.DOWNLOAD),
        ("P", AppCommand.PROCESS_PERIOD),
        ("H", AppCommand.HISTORY),
        ("V", AppCommand.VERIFY_SYSTEM),
        ("C", AppCommand.CONFIGURE),
        ("A", AppCommand.ACCOUNTS),
    ],
)
def test_a_key_resolves_to_its_application_command(key: str, command: AppCommand) -> None:
    decision = menu_map.decide(key)

    assert decision == menu_map.CommandRequest(command)
    assert not isinstance(decision, menu_map.ExitRequest)


def test_the_exit_key_requests_exit_and_asks_the_application_nothing() -> None:
    decision = menu_map.decide("S")

    assert decision == menu_map.ExitRequest()
    assert not hasattr(decision, "command")


@pytest.mark.parametrize("key", ["d", "p", "h", "v", "c", "a", "s", " d ", "s\n"])
def test_a_key_is_normalized_rather_than_rejected_for_its_case(key: str) -> None:
    assert menu_map.decide(key) == menu_map.decide(key.strip().upper())


@pytest.mark.parametrize("key", ["X", "", "DD", "1", "descargar"])
def test_an_unknown_key_is_a_caller_bug_not_a_no_op(key: str) -> None:
    with pytest.raises(menu_map.UnknownMenuKeyError):
        menu_map.decide(key)


@pytest.mark.parametrize("key", [None, 3, ["D"], {"key": "D"}])
def test_a_non_string_key_is_refused(key: object) -> None:
    with pytest.raises(menu_map.UnknownMenuKeyError):
        menu_map.decide(key)


def test_the_error_names_the_key_and_the_shipped_set() -> None:
    with pytest.raises(menu_map.UnknownMenuKeyError) as caught:
        menu_map.decide("Z")

    assert "Z" in str(caught.value)
    assert "D" in str(caught.value)
    assert caught.value.key == "Z"


def test_the_command_vocabulary_has_no_exit_member() -> None:
    # Exit is lifecycle, so there is no enum member to name it.
    assert "EXIT" not in {member.name for member in AppCommand}
    assert menu_map.EXIT_KEY not in menu_map.MENU_COMMANDS


def test_the_shipped_keys_are_a_closed_set_of_seven() -> None:
    # §10a: [A] (cuentas) sits right after [C]; the exit row stays last.
    assert menu_map.MENU_KEYS == ("C", "A", "D", "P", "H", "V", "S")
    assert menu_map.MENU_KEYS[-1] == menu_map.EXIT_KEY
