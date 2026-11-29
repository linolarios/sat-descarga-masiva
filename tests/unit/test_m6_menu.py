"""M6-CLI-3D: the menu catalogue is one list, and availability is not a second one (§7b).

§7b asks for a menu where the future is visible and honest: one option works, the
rest are announced. That is only trustworthy if *shown* and *typable* come from the
same rows, so this module has one catalogue and two views of it — never two lists.

The tests pin the invariants that make that safe: keys are unique and resolvable,
only ``Salir`` is enabled, a deferred row has no command (so nothing can dispatch by
accident), and resolution is forgiving about case and whitespace but never invents
an action.
"""

from __future__ import annotations

import pytest

from sat_descarga_masiva.cli.menu import (
    MENU_ACTIONS,
    Action,
    Command,
    declared_keys,
    deferred_actions,
    enabled_actions,
    resolve,
)


def test_the_catalogue_is_the_documented_set() -> None:
    assert declared_keys() == ("s", "d", "p", "h", "r", "e", "c", "v")


def test_exactly_one_option_is_enabled() -> None:
    enabled = enabled_actions()

    assert [action.label for action in enabled] == ["Salir"]
    assert enabled[0].command is Command.EXIT


def test_every_other_option_is_announced_and_disabled() -> None:
    deferred = deferred_actions()

    assert len(deferred) == 7
    assert all(action.command is None for action in deferred)
    assert all(not action.available for action in deferred)


def test_the_two_views_partition_the_catalogue() -> None:
    assert len(enabled_actions()) + len(deferred_actions()) == len(MENU_ACTIONS)
    assert set(enabled_actions()) | set(deferred_actions()) == set(MENU_ACTIONS)


def test_keys_are_unique_and_labels_are_copy() -> None:
    keys = [action.key for action in MENU_ACTIONS]

    assert len(keys) == len(set(keys))
    assert all(action.label == action.label.strip() for action in MENU_ACTIONS)
    assert all(action.label for action in MENU_ACTIONS)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("s", "s"), ("S", "s"), (" d ", "d"), ("D\n", "d")],
)
def test_resolution_forgives_case_and_whitespace(typed: str, expected: str) -> None:
    action = resolve(typed)

    assert action is not None
    assert action.key == expected


def test_a_deferred_option_still_resolves() -> None:
    # The shell has to be able to say *why* nothing happened.
    action = resolve("d")

    assert action is not None
    assert action.available is False


def test_an_undeclared_key_resolves_to_nothing() -> None:
    assert resolve("z") is None
    assert resolve("") is None
    assert resolve("descargar") is None


def test_a_custom_catalogue_is_resolved_instead_of_the_default() -> None:
    custom = (Action("x", "Ejecutar", Command.HEALTH),)

    assert resolve("x", custom) is not None
    assert resolve("s", custom) is None
