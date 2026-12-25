"""§10a: ``chart_values_of`` bounds a submitted chart's *shape*; it never judges its *meaning*.

The transport must not hand the provider an unbounded object, but which names are real roles is
``build_draft``'s job (it reports each unknown one per row). So this function accepts a name it
does not know, accepts a blank account (an unassigned role) and refuses only what is malformed.
"""

from __future__ import annotations

import pytest

from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.desktop.screen_map import (
    MAX_CHART_FIELD_NAME_LENGTH,
    MAX_CHART_FIELDS,
    MAX_FIELD_LENGTH,
    MAX_FIELDS,
    InvalidScreenParamsError,
    chart_values_of,
)


def test_an_absent_chart_stays_absent() -> None:
    assert chart_values_of(None) is None


def test_a_form_with_one_entry_per_role_is_accepted_though_it_is_over_the_generic_cap() -> None:
    """The reason this function exists: ``values_of`` would refuse a chart with this many rows."""
    form = {role.value: "" for role in AccountRole}
    assert len(form) > MAX_FIELDS
    assert chart_values_of(form) == form


def test_a_blank_account_is_kept_because_it_means_unassigned() -> None:
    assert chart_values_of({"ingresos": "", "gasto": "  "}) == {"ingresos": "", "gasto": "  "}


def test_an_unknown_role_name_is_not_this_functions_to_refuse() -> None:
    assert chart_values_of({"no_es_un_rol": "401"}) == {"no_es_un_rol": "401"}


def test_the_bound_is_exactly_the_chart_cap() -> None:
    assert chart_values_of({f"f{index}": "" for index in range(MAX_CHART_FIELDS)}) is not None
    with pytest.raises(InvalidScreenParamsError, match="more entries"):
        chart_values_of({f"f{index}": "" for index in range(MAX_CHART_FIELDS + 1)})


def test_the_name_and_value_lengths_are_bounded() -> None:
    assert chart_values_of({"n" * MAX_CHART_FIELD_NAME_LENGTH: "x" * MAX_FIELD_LENGTH})
    with pytest.raises(InvalidScreenParamsError, match="longer than a role"):
        chart_values_of({"n" * (MAX_CHART_FIELD_NAME_LENGTH + 1): "1"})
    with pytest.raises(InvalidScreenParamsError, match="longer than a value"):
        chart_values_of({"ingresos": "x" * (MAX_FIELD_LENGTH + 1)})


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (["ingresos"], "must be an object"),
        ("ingresos=401", "must be an object"),
        (5, "must be an object"),
        ({"ingresos": 401}, "as text"),
        ({"ingresos": None}, "as text"),
        ({"ingresos": ["401"]}, "as text"),
        ({"": "401"}, "field name"),
        ({"   ": "401"}, "field name"),
        ({1: "401"}, "field name"),
    ],
)
def test_a_malformed_form_is_refused(value: object, message: str) -> None:
    with pytest.raises(InvalidScreenParamsError, match=message):
        chart_values_of(value)
