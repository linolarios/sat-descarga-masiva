"""M5: §9's representability gate — every rule, one stable refusal code each.

The gate is the reason §9 trusts the file: a value the active `DiotLayoutProfile` cannot hold is
*refused*, never coerced. Each test below pins one condition and its code, because a refusal a
human cannot act on is barely better than a wrong file.

The rounding table is here too: the DIOT carries whole pesos, and the convention the profile
declares is nearest-peso with an exact ``.50`` going **down** — which is exactly what Python's
``round()`` does not do, so the values are computed with `Decimal`.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from sat_descarga_masiva.diot.layout import AmountRounding
from sat_descarga_masiva.diot.profiles.diot_2025 import DIOT_2025
from sat_descarga_masiva.diot.projection import DiotProjection, DiotRow
from sat_descarga_masiva.diot.render import DiotRefusalCode, refusals, render, row_values

#: Explicitly synthetic: a profile variant for testing, labelled as such in its own source.
TEST_ONLY = replace(
    DIOT_2025,
    source_document="TEST-ONLY synthetic layout (never SAT-conformant): gate tests only",
)

VENDOR = "BBB010101BBB"


def _row(*, amounts: dict[str, Decimal] | None = None, **identification: str) -> DiotRow:
    """A national vendor row that is representable unless a test says otherwise."""
    return DiotRow(
        vendor_rfc=identification.pop("vendor_rfc", VENDOR),
        amounts=amounts
        if amounts is not None
        else {"tasa16_total": Decimal("100"), "tasa16_acred_exclusiva": Decimal("16")},
        **identification,
    )


def _codes(row: DiotRow, *, profile: object = TEST_ONLY) -> list[str]:
    projection = DiotProjection(period="2025-05", client_rfc="AAA010101AAA", rows=(row,))
    return [finding.code for finding in refusals(projection=projection, profile=profile)]  # type: ignore[arg-type]


def _foreign(**overrides: str) -> DiotRow:
    """A foreign vendor row that is representable unless a test says otherwise."""
    values = {
        "vendor_rfc": "",
        "tipo_tercero": "05",
        "tipo_operacion": "02",
        "num_id_fiscal": "DE123456789",
        "nombre_extranjero": "Beispiel GmbH",
        "pais": "DEU",
        "lugar_jurisdiccion": "",
    }
    values.update(overrides)
    return _row(**values)


# --- the whole-peso convention ----------------------------------------------------------


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("100.01", "100"),
        ("100.49", "100"),
        ("100.50", "100"),  # an exact half-peso goes down — not Python's round()
        ("100.51", "101"),
        ("100.99", "101"),
        ("101.50", "101"),
        ("101.51", "102"),
        ("100", "100"),
        ("0", "0"),
    ],
)
def test_the_peso_rule_rounds_the_fractional_part_the_instructivo_s_way(
    written: str, expected: str
) -> None:
    row = _row(amounts={"tasa16_total": Decimal(written), "tasa16_acred_exclusiva": Decimal("0")})

    assert _codes(row) == []
    assert row_values(row, TEST_ONLY)["tasa16_total"] == expected


def test_a_fractional_amount_is_refused_while_no_rounding_rule_is_declared() -> None:
    profile = replace(TEST_ONLY, amount_rounding=None)
    row = _row(amounts={"tasa16_total": Decimal("100.50")})

    assert _codes(row, profile=profile) == [DiotRefusalCode.ROUNDING_UNCONFIRMED.value]


def test_a_declared_rule_is_the_one_applied() -> None:
    half_up = replace(TEST_ONLY, amount_rounding=AmountRounding.HALF_UP)
    truncating = replace(TEST_ONLY, amount_rounding=AmountRounding.TRUNCATE)
    row = _row(amounts={"tasa16_total": Decimal("100.50")})

    assert row_values(row, half_up)["tasa16_total"] == "101"
    assert row_values(row, truncating)["tasa16_total"] == "100"
    assert row_values(row, TEST_ONLY)["tasa16_total"] == "100"  # the profile's own convention


# --- amounts ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (Decimal("-1"), DiotRefusalCode.VALUE_UNREPRESENTABLE),
        (Decimal("1" + "0" * 15), DiotRefusalCode.VALUE_UNREPRESENTABLE),
        (Decimal("NaN"), DiotRefusalCode.NON_FINITE_AMOUNT),
        (Decimal("Infinity"), DiotRefusalCode.NON_FINITE_AMOUNT),
        (Decimal("-Infinity"), DiotRefusalCode.NON_FINITE_AMOUNT),
    ],
)
def test_an_amount_outside_the_field_domain_is_refused(value: Decimal, code: str) -> None:
    row = _row(amounts={"tasa16_total": value})

    assert _codes(row) == [code.value]


def test_fourteen_digits_is_the_widest_representable_amount() -> None:
    row = _row(
        amounts={
            "tasa16_total": Decimal("99999999999999"),
            "tasa16_acred_exclusiva": Decimal("0"),
        }
    )

    assert _codes(row) == []
    assert row_values(row, TEST_ONLY)["tasa16_total"] == "99999999999999"


def test_a_field_the_layout_does_not_have_is_refused() -> None:
    row = _row(amounts={"iva_en_el_extranjero": Decimal("1")})

    assert _codes(row) == [DiotRefusalCode.VALUE_UNREPRESENTABLE.value]


def test_devoluciones_may_not_exceed_their_valor_total() -> None:
    row = _row(
        amounts={
            "tasa16_total": Decimal("100"),
            "tasa16_devoluciones": Decimal("101"),
            "tasa16_acred_exclusiva": Decimal("0"),
        }
    )

    assert _codes(row) == [DiotRefusalCode.DEVOLUCIONES_EXCEED_TOTAL.value]


def test_an_acreditable_figure_needs_its_valor_total() -> None:
    row = _row(amounts={"tasa16_acred_exclusiva": Decimal("16")})

    assert _codes(row) == [DiotRefusalCode.ACREDITABLE_WITHOUT_TOTAL.value]


# --- the identification block, field 1–2 ------------------------------------------------


def test_a_third_party_type_outside_the_catalog_is_refused() -> None:
    assert _codes(_row(tipo_tercero="99")) == [DiotRefusalCode.INVALID_THIRD_PARTY_TYPE.value]


def test_an_operation_the_profile_does_not_declare_is_refused_rather_than_guessed() -> None:
    profile = replace(TEST_ONLY, tipo_operacion_nacional=None)

    assert _codes(_row(), profile=profile) == [DiotRefusalCode.OPERATION_UNRESOLVED.value]


@pytest.mark.parametrize("operation", ["02", "03", "06", "08", "85"])
def test_every_national_operation_the_catalog_allows_is_accepted(operation: str) -> None:
    assert _codes(_row(tipo_operacion=operation)) == []


def test_an_operation_from_another_third_party_type_is_refused() -> None:
    """07 is a foreign-import operation; a national provider may not carry it (§3.1)."""
    assert _codes(_row(tipo_operacion="07")) == [DiotRefusalCode.OPERATION_NOT_ALLOWED.value]


# --- the identification block, fields 3–7 -----------------------------------------------


def test_a_national_row_without_an_rfc_is_refused() -> None:
    assert _codes(_row(vendor_rfc="")) == [DiotRefusalCode.INVALID_RFC.value]


@pytest.mark.parametrize("rfc", ["AAA0101AAA", "AAA010101AAAA", "aaa010101aaa!", "XAXX01010100"])
def test_a_malformed_rfc_is_refused(rfc: str) -> None:
    assert _codes(_row(vendor_rfc=rfc)) == [DiotRefusalCode.INVALID_RFC.value]


def test_a_global_third_party_carries_the_generic_rfc_and_no_foreign_data() -> None:
    global_row = _row(vendor_rfc="XAXX010101000", tipo_tercero="15", tipo_operacion="87")

    assert _codes(global_row) == []
    assert row_values(global_row, TEST_ONLY)["rfc"] == "XAXX010101000"


def test_a_global_third_party_with_another_rfc_is_refused() -> None:
    row = _row(vendor_rfc=VENDOR, tipo_tercero="15", tipo_operacion="87")

    assert _codes(row) == [DiotRefusalCode.INVALID_RFC.value]


def test_a_foreign_row_is_representable_with_a_catalog_country() -> None:
    assert _codes(_foreign()) == []


def test_a_foreign_row_must_state_its_tax_identifier() -> None:
    assert _codes(_foreign(num_id_fiscal="")) == [
        DiotRefusalCode.MISSING_FOREIGN_IDENTIFICATION.value
    ]


def test_a_foreign_row_must_state_its_name() -> None:
    assert _codes(_foreign(nombre_extranjero="")) == [DiotRefusalCode.MISSING_FOREIGN_NAME.value]


def test_a_foreign_row_must_state_a_country() -> None:
    assert _codes(_foreign(pais="")) == [DiotRefusalCode.MISSING_COUNTRY.value]


def test_a_country_outside_the_sat_catalog_is_refused() -> None:
    assert _codes(_foreign(pais="XXX")) == [DiotRefusalCode.INVALID_COUNTRY.value]


def test_zzz_requires_its_jurisdiction_detail() -> None:
    assert _codes(_foreign(pais="ZZZ")) == [DiotRefusalCode.MISSING_JURISDICTION.value]
    assert _codes(_foreign(pais="ZZZ", lugar_jurisdiccion="Isla de Man")) == []


def test_a_jurisdiction_detail_is_refused_when_the_country_is_known() -> None:
    assert _codes(_foreign(lugar_jurisdiccion="Isla de Man")) == [
        DiotRefusalCode.VALUE_NOT_ALLOWED.value
    ]


def test_a_foreign_rfc_is_refused_because_the_field_must_stay_empty() -> None:
    assert _codes(_foreign(vendor_rfc=VENDOR)) == [DiotRefusalCode.VALUE_NOT_ALLOWED.value]


@pytest.mark.parametrize("field", ["num_id_fiscal", "nombre_extranjero", "lugar_jurisdiccion"])
def test_a_national_row_may_not_fill_the_foreign_fields(field: str) -> None:
    assert _codes(_row(**{field: "x"})) == [DiotRefusalCode.VALUE_NOT_ALLOWED.value]


def test_a_national_row_may_not_state_a_country() -> None:
    assert _codes(_row(pais="USA")) == [DiotRefusalCode.VALUE_NOT_ALLOWED.value]


def test_a_manifiesto_outside_the_catalog_is_refused() -> None:
    assert _codes(_row(manifiesto="03")) == [DiotRefusalCode.INVALID_MANIFESTO.value]
    assert _codes(_row(manifiesto="02")) == []  # "02 No" is a real answer


def test_a_text_field_wider_than_its_declared_width_is_refused() -> None:
    assert _codes(_foreign(nombre_extranjero="X" * 301)) == [
        DiotRefusalCode.VALUE_UNREPRESENTABLE.value
    ]
    assert _codes(_foreign(num_id_fiscal="X" * 41)) == [DiotRefusalCode.VALUE_UNREPRESENTABLE.value]


def test_the_gate_never_coerces_a_refused_row_into_a_file() -> None:
    projection = DiotProjection(
        period="2025-05", client_rfc="AAA010101AAA", rows=(_row(tipo_tercero="99"),)
    )

    with pytest.raises(ValueError, match="diot_invalid_third_party_type"):
        render(projection=projection, profile=TEST_ONLY)
