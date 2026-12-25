"""§10a: the pure chart-draft core — skeleton, validation, content hash, version rule.

No I/O here: these tests pin the properties the ``[A]`` screen relies on. Expected values are
derived from the specification (every `AccountRole` once; versions are opaque integers whose
progression never reuses one), not from running the code under test.
"""

from __future__ import annotations

import pytest

from sat_descarga_masiva.application.chart_draft import (
    ChartDraft,
    InvalidChartDraft,
    build_draft,
    content_hash,
    generate_skeleton,
    highest_integer_version,
    next_version,
    unassigned_roles,
)
from sat_descarga_masiva.contabilidad.classification import AccountingCategory
from sat_descarga_masiva.contabilidad.roles import AccountRole

# --- §10a/guard and §10a/generate ---------------------------------------------------------


def test_the_skeleton_names_exactly_the_roles_the_rules_can_target() -> None:
    """§10a/guard: adding a role to the enum must force it into the skeleton."""
    skeleton = generate_skeleton()
    assert set(skeleton.accounts) == set(AccountRole)
    assert len(skeleton.accounts) == len(AccountRole)  # each role once


def test_the_skeleton_invents_no_number_and_classifies_nothing() -> None:
    """Prime directive: blanks only, an empty classification, the seeded version."""
    skeleton = generate_skeleton()
    assert all(value == "" for value in skeleton.accounts.values())
    assert dict(skeleton.classification) == {}
    assert skeleton.mapping_version == "1"
    assert unassigned_roles(skeleton) == tuple(AccountRole)


def test_the_skeleton_role_order_is_the_enum_order() -> None:
    """§10a/determinism: a fixed order, so two generations are identical."""
    assert list(generate_skeleton().accounts) == list(AccountRole)
    assert generate_skeleton() == generate_skeleton()


# --- §10a/validation ----------------------------------------------------------------------


def test_blank_and_whitespace_accounts_are_unassigned_not_errors() -> None:
    draft = build_draft(
        mapping_version="1",
        accounts={"ingresos": "  401-001 ", "clientes": "   ", "clearing": None, "gasto": ""},  # type: ignore[dict-item]
        classification={},
    )
    assert draft.accounts[AccountRole.INGRESOS] == "401-001"
    assert set(unassigned_roles(draft)) == set(AccountRole) - {AccountRole.INGRESOS}


@pytest.mark.parametrize(
    ("accounts", "classification", "field", "reason"),
    [
        ({"ingreso": "401"}, {}, "cuenta.ingreso", "unknown_role"),
        ({"ingresos": 401}, {}, "cuenta.ingresos", "not_text"),
        ({"ingresos": ["401"]}, {}, "cuenta.ingresos", "not_text"),
        ({}, {"8411150": "gasto"}, "clave.8411150", "malformed_clave"),
        ({}, {"8411150A": "gasto"}, "clave.8411150A", "malformed_clave"),
        ({}, {"84111506": "capital"}, "clave.84111506", "unknown_category"),
    ],
)
def test_an_invalid_draft_is_refused_with_the_offending_field(
    accounts: dict[str, object], classification: dict[str, object], field: str, reason: str
) -> None:
    with pytest.raises(InvalidChartDraft) as caught:
        build_draft(mapping_version="1", accounts=accounts, classification=classification)
    assert (field, reason) in {(fault.field, fault.reason) for fault in caught.value.faults}


def test_every_fault_is_reported_not_only_the_first() -> None:
    with pytest.raises(InvalidChartDraft) as caught:
        build_draft(
            mapping_version="1",
            accounts={"nope": "1", "ingresos": 5},
            classification={"x": "gasto"},
        )
    assert len(caught.value.faults) == 3


def test_a_blank_version_is_refused() -> None:
    with pytest.raises(InvalidChartDraft):
        build_draft(mapping_version="  ", accounts={}, classification={})


def test_claves_are_kept_sorted_so_serialization_cannot_depend_on_input_order() -> None:
    draft = build_draft(
        mapping_version="1",
        accounts={},
        classification={"84111506": "gasto", "01010101": "inventario"},
    )
    assert list(draft.classification) == ["01010101", "84111506"]


# --- content hash -------------------------------------------------------------------------


def _draft(
    accounts: dict[str, str], classification: dict[str, str], version: str = "1"
) -> ChartDraft:
    return build_draft(mapping_version=version, accounts=accounts, classification=classification)


def test_the_hash_ignores_the_version_and_the_input_order() -> None:
    first = _draft({"ingresos": "401", "gasto": "601"}, {"84111506": "gasto"}, "1")
    second = _draft({"gasto": "601", "ingresos": "401"}, {"84111506": "gasto"}, "9")
    assert content_hash(first) == content_hash(second)


def test_the_hash_changes_when_either_table_changes() -> None:
    base = _draft({"ingresos": "401"}, {})
    assert content_hash(base) != content_hash(_draft({"ingresos": "402"}, {}))
    assert content_hash(base) != content_hash(_draft({"ingresos": "401"}, {"84111506": "gasto"}))
    assert content_hash(_draft({}, {"84111506": "gasto"})) != content_hash(
        _draft({}, {"84111506": "inventario"})
    )


def test_assigning_then_blanking_a_role_is_the_same_content_as_never_assigning() -> None:
    assert content_hash(_draft({"ingresos": "   "}, {})) == content_hash(generate_skeleton())


# --- §10a/versioning (decision D4) --------------------------------------------------------


@pytest.mark.parametrize(
    ("saved", "journal", "changed", "expected"),
    [
        (None, 0, True, "1"),  # first save of a client with no file and no journal
        (None, 4, True, "5"),  # a deleted file must not let a booked version be reused
        ("3", 0, False, "3"),  # unchanged: a no-op
        ("3", 9, False, "3"),  # unchanged stays, whatever the journal says
        ("3", 0, True, "4"),
        ("3", 7, True, "8"),  # the journal is ahead of the file: never reuse 4..7
        ("2026.01", 0, True, "1"),  # legacy tokens count as 0
        ("demo-1", 2, True, "3"),
        ("2026.01", 0, False, "2026.01"),
    ],
)
def test_the_next_version_never_reuses_one_and_only_moves_on_change(
    saved: str | None, journal: int, changed: bool, expected: str
) -> None:
    assert next_version(saved_version=saved, journal_highest=journal, changed=changed) == expected


def test_the_highest_integer_ignores_legacy_tokens() -> None:
    assert highest_integer_version(["2026.01", "demo-1", "3", "12", "x"]) == 12
    assert highest_integer_version([]) == 0
    assert highest_integer_version(["2026.01"]) == 0


def test_a_category_is_one_of_the_enum() -> None:
    draft = _draft({}, {"84111506": "activo_fijo"})
    assert draft.classification["84111506"] is AccountingCategory.ACTIVO_FIJO
