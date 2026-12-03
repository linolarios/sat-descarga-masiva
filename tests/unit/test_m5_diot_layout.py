"""M5: §9's versioned 2025 layout, the catalogs it names, and the gate's profile-level rules.

The production profile is now **documentary-verified**: every assertion below is checkable against
the SAT instructive named in its `source_document` — 54 fields in five blocks, the field widths,
the conditional obligations of the identification block, and the closed catalogs. What this file
does *not* assert is that the SAT platform has accepted a file this build produced; that is an
external validation, and `specification_verified` never claimed it.

A synthetic profile (`TEST_ONLY`) still exists so a variant can be tested, and it says so in its
own `source_document`, so no test can present a made-up layout as SAT-conformant.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from sat_descarga_masiva.diot.catalogs import (
    COUNTRIES,
    COUNTRY_OTHER,
    GLOBAL_RFC,
    MANIFIESTOS,
    OPERATIONS_BY_THIRD_PARTY,
    THIRD_PARTY_EXTRANJERO,
    THIRD_PARTY_GLOBAL,
    THIRD_PARTY_NACIONAL,
    THIRD_PARTY_TYPES,
)
from sat_descarga_masiva.diot.layout import AmountRounding, DiotField, DiotLayoutProfile, FieldKind
from sat_descarga_masiva.diot.profiles.diot_2025 import DIOT_2025
from sat_descarga_masiva.diot.projection import DiotProjection, DiotRow
from sat_descarga_masiva.diot.render import DiotRefusalCode, refusals, render

#: Explicitly synthetic: it exists so a profile variant can be tested without pretending the SAT
#: ever published it. `source_document` says so in the profile itself.
TEST_ONLY = replace(
    DIOT_2025,
    source_document="TEST-ONLY synthetic layout (never SAT-conformant): encoder tests only",
)


def _projection(
    *, amounts: dict[str, Decimal] | None = None, period: str = "2025-05"
) -> DiotProjection:
    row = DiotRow(
        vendor_rfc="BBB010101BBB",
        amounts=amounts
        if amounts is not None
        else {
            "tasa16_total": Decimal("100"),
            "tasa16_acred_exclusiva": Decimal("16"),
        },
    )
    return DiotProjection(period=period, client_rfc="AAA010101AAA", rows=(row,))


# --- the profile as data ---------------------------------------------------------------


def test_the_profile_is_fifty_four_fields_in_the_document_s_five_blocks() -> None:
    assert DIOT_2025.field_count == 54
    assert len(DIOT_2025.fields) == 54
    assert tuple(field.ordinal for field in DIOT_2025.fields) == tuple(range(1, 55))

    blocks = {"identificación": (1, 7), "actos": (8, 17), "acreditable": (18, 27)}
    blocks["no acreditable"] = (28, 47)
    blocks["datos adicionales"] = (48, 54)
    sizes = tuple(high - low + 1 for low, high in blocks.values())
    assert sizes == (7, 10, 10, 20, 7)
    assert sum(sizes) == DIOT_2025.field_count


def test_the_ordinals_land_on_the_names_the_instructivo_gives_them() -> None:
    names = {field.ordinal: field.name for field in DIOT_2025.fields}

    assert names[1] == "tipo_tercero"
    assert names[2] == "tipo_operacion"
    assert names[3] == "rfc"
    assert names[6] == "pais"
    assert names[7] == "lugar_jurisdiccion"
    assert names[8] == "norte_total"
    assert names[9] == "norte_devoluciones"
    assert names[12] == "tasa16_total"
    assert names[18] == "norte_acred_exclusiva"
    assert names[22] == "tasa16_acred_exclusiva"
    assert names[28] == "norte_no_acred_proporcion"
    assert names[31] == "norte_no_acred_no_objeto"
    assert names[47] == "importacion_intangibles_no_acred_no_objeto"
    assert names[48] == "iva_retenido"
    assert names[53] == "no_objeto_sin_establecimiento"
    assert names[54] == "manifiesto"


def test_the_file_properties_are_the_ones_section_two_and_three_state() -> None:
    assert DIOT_2025.encoding == "utf-8"
    assert DIOT_2025.delimiter == "|"
    assert DIOT_2025.line_terminator == "\n"
    assert DIOT_2025.effective_from == "2025-01"
    assert DIOT_2025.effective_to is None
    assert DIOT_2025.version == "2025.1"


def test_the_declared_widths_are_the_instructivo_s() -> None:
    widths = {field.name: field.max_length for field in DIOT_2025.fields}
    amounts = {widths[field.name] for field in DIOT_2025.fields if field.kind is FieldKind.AMOUNT}

    assert widths["tipo_tercero"] == 2
    assert widths["tipo_operacion"] == 2
    assert widths["rfc"] == 13
    assert widths["num_id_fiscal"] == 40
    assert widths["nombre_extranjero"] == 300
    assert widths["lugar_jurisdiccion"] == 300
    assert widths["manifiesto"] == 2
    assert amounts == {14}  # every amount field is "Numérico máximo 14 posiciones"


def test_the_country_field_is_three_characters_wide_despite_the_table_s_two() -> None:
    """§3.1 types país as "2 posiciones" while §5's catalog and the §3.6 example use three."""
    pais = DIOT_2025.field("pais")

    assert pais.max_length == 3
    assert pais.kind is FieldKind.TEXT


def test_the_conditional_obligations_are_stated_on_the_fields_they_bind() -> None:
    conditional = {field.name: field.conditional for field in DIOT_2025.fields}
    optional_amounts = all(
        not field.required for field in DIOT_2025.fields if field.kind is FieldKind.AMOUNT
    )

    assert DIOT_2025.field("tipo_tercero").required is True
    assert DIOT_2025.field("tipo_operacion").required is True
    assert DIOT_2025.field("manifiesto").required is True
    assert "nacional y global" in (conditional["rfc"] or "")
    assert "extranjero" in (conditional["num_id_fiscal"] or "")
    assert "extranjero" in (conditional["nombre_extranjero"] or "")
    assert "extranjero" in (conditional["pais"] or "")
    assert "ZZZ" in (conditional["lugar_jurisdiccion"] or "")
    assert optional_amounts  # 3.2–3.5 mark every amount "Opcional"


def test_the_profile_is_marked_verified_and_names_the_document_it_was_read_from() -> None:
    source = DIOT_2025.source_document

    assert DIOT_2025.specification_verified is True
    assert DIOT_2025.is_authoritative is True
    assert "Instructivo para el armado del archivo de carga masiva" in source
    assert "Enero 2025" in source
    assert "2025 EN ADELANTE" in source
    # the country-width discrepancy is recorded where the profile can be read…
    assert "2 posiciones" in source and "three-letter" in source
    # …and so is the fact that rounding and the terminator are implementation decisions
    assert "HALF_DOWN" in source and "implementation decision" in source


def test_the_profile_declares_the_peso_rounding_rule_and_the_operation_it_writes() -> None:
    assert DIOT_2025.amount_rounding is AmountRounding.HALF_DOWN
    assert DIOT_2025.tipo_operacion_nacional == "85"  # "Otros", the documented decision


def test_a_profile_that_counts_its_fields_wrongly_cannot_exist() -> None:
    with pytest.raises(ValueError, match="field_count"):
        replace(DIOT_2025, field_count=47)


def test_a_profile_without_a_source_document_cannot_exist() -> None:
    with pytest.raises(ValueError, match="source_document"):
        replace(DIOT_2025, source_document="  ")


def test_a_profile_whose_ordinals_skip_cannot_exist() -> None:
    broken = (*DIOT_2025.fields[:-1], DiotField(60, "manifiesto", FieldKind.CODE, 2, required=True))
    with pytest.raises(ValueError, match="ordinal order"):
        replace(DIOT_2025, fields=broken)


def test_a_profile_covering_a_period_is_asked_by_month() -> None:
    assert DIOT_2025.covers("2025-01")
    assert DIOT_2025.covers("2031-12")
    assert not DIOT_2025.covers("2024-12")  # the 2025 layout is not retroactive here


# --- the catalogs (§3.1, §3.5, §5) ------------------------------------------------------


def test_the_third_party_and_operation_catalogs_are_the_document_s() -> None:
    assert THIRD_PARTY_TYPES == (THIRD_PARTY_NACIONAL, THIRD_PARTY_EXTRANJERO, THIRD_PARTY_GLOBAL)
    assert THIRD_PARTY_TYPES == ("04", "05", "15")
    operations = OPERATIONS_BY_THIRD_PARTY
    assert operations[THIRD_PARTY_NACIONAL] == frozenset({"02", "03", "06", "08", "85"})
    assert operations[THIRD_PARTY_EXTRANJERO] == frozenset({"02", "03", "07"})
    assert operations[THIRD_PARTY_GLOBAL] == frozenset({"87"})
    assert MANIFIESTOS == ("01", "02")
    assert GLOBAL_RFC == "XAXX010101000"


def test_the_country_catalog_is_the_complete_section_five_table() -> None:
    assert len(COUNTRIES) == 249  # the instructivo's own table, alpha-3, nothing invented
    assert COUNTRIES["USA"] == "Estados Unidos (los)"
    assert COUNTRIES["CAN"] == "Canadá"
    assert COUNTRIES["DEU"] == "Alemania"
    assert COUNTRIES[COUNTRY_OTHER] == "Otro"
    assert all(len(code) == 3 and code.isupper() for code in COUNTRIES)
    assert all(description.strip() for description in COUNTRIES.values())


# --- the gate's profile-level rules -----------------------------------------------------


def test_an_unverified_profile_emits_nothing_even_when_the_rows_are_perfect() -> None:
    unverified = replace(TEST_ONLY, specification_verified=False)

    blocking = refusals(projection=_projection(), profile=unverified)

    assert [finding.code for finding in blocking] == [DiotRefusalCode.PROFILE_UNVERIFIED.value]
    with pytest.raises(ValueError, match="diot_profile_unverified"):
        render(projection=_projection(), profile=unverified)


def test_the_verified_profile_writes_a_representable_month() -> None:
    text = render(projection=_projection(), profile=DIOT_2025)

    assert refusals(projection=_projection(), profile=DIOT_2025) == ()
    assert text.rstrip("\n").split("|")[2] == "BBB010101BBB"


def test_a_period_the_profile_does_not_cover_is_refused() -> None:
    blocking = refusals(projection=_projection(period="2024-05"), profile=TEST_ONLY)

    assert {finding.code for finding in blocking} == {DiotRefusalCode.LAYOUT_NOT_IN_EFFECT.value}


def test_the_profile_type_is_closed_about_what_it_can_represent() -> None:
    with pytest.raises(ValueError, match="no field"):
        DIOT_2025.field("iva_fantasma")
    with pytest.raises(ValueError, match="one character"):
        replace(DIOT_2025, delimiter="||")
    assert isinstance(DIOT_2025, DiotLayoutProfile)
