"""M5: the `.txt` itself — the bytes, not an in-memory list of fields.

The gate decides *whether*, this module decides *how*, and §9's file is a byte-level contract:
UTF-8, ``|`` between fields, 54 fields per row, no header, no trailing pipe, whole pesos as plain
digits, leading zeroes intact. Every assertion below therefore reads the serialized bytes and
parses them independently — a serializer validated only against its own helper would prove
nothing about the file.

Line terminator and the absence of a trailing pipe are *implementation decisions* (the 2025
instructive does not state a terminator; its §3.6 example shows 53 pipes and nothing after the
manifiesto). They are pinned here so a future change is deliberate.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from sat_descarga_masiva.diot.profiles.diot_2025 import DIOT_2025
from sat_descarga_masiva.diot.projection import DiotProjection, DiotRow
from sat_descarga_masiva.diot.render import serialize
from sat_descarga_masiva.infrastructure.output.filesystem_output import FilesystemOutputSink

FIELD_COUNT = 54
DELIMITERS_PER_ROW = FIELD_COUNT - 1

NATIONAL = DiotRow(
    vendor_rfc="BBB010101BBB",
    amounts={
        "tasa16_total": Decimal("1000"),
        "tasa16_devoluciones": Decimal("10"),
        "tasa16_acred_exclusiva": Decimal("160"),
        "iva_retenido": Decimal("4"),
    },
    documents=2,
)

WITHHOLDING_ONLY = DiotRow(
    vendor_rfc="CCC010101CCC",
    amounts={"tasa16_total": Decimal("200"), "tasa16_acred_exclusiva": Decimal("32")},
)

FOREIGN = DiotRow(
    vendor_rfc="",
    tipo_tercero="05",
    tipo_operacion="02",
    num_id_fiscal="DE123456789",
    nombre_extranjero="Beispiel Gerät GmbH",
    pais="DEU",
    amounts={"importacion_tangibles_total": Decimal("500")},
)

GLOBAL = DiotRow(
    vendor_rfc="XAXX010101000",
    tipo_tercero="15",
    tipo_operacion="87",
    amounts={"tasa16_total": Decimal("0")},
    manifiesto="02",
)


def _projection(*rows: DiotRow, period: str = "2025-05") -> DiotProjection:
    return DiotProjection(period=period, client_rfc="AAA010101AAA", rows=rows or (NATIONAL,))


def _rows(content: bytes) -> list[list[str]]:
    """Parse the file the way the platform would: by pipes, then by lines."""
    return [line.split("|") for line in content.decode("utf-8").splitlines()]


# --- the byte-level contract ------------------------------------------------------------


def test_the_file_is_utf8_without_a_bom_and_decodes_cleanly() -> None:
    content = serialize(projection=_projection(FOREIGN), profile=DIOT_2025)

    assert isinstance(content, bytes)
    assert not content.startswith(
        b"\xef\xbb\xbf"
    )  # no BOM: the instructivo asks for UTF-8, no more
    assert content.decode("utf-8").startswith("05|02|")
    assert "Beispiel Gerät GmbH" in content.decode("utf-8")


def test_a_row_is_fifty_four_fields_with_fifty_three_delimiters() -> None:
    content = serialize(projection=_projection(NATIONAL), profile=DIOT_2025)

    line = content.decode("utf-8").splitlines()[0]
    assert len(line.split("|")) == FIELD_COUNT
    assert line.count("|") == DELIMITERS_PER_ROW


def test_no_trailing_pipe_follows_field_fifty_four() -> None:
    content = serialize(projection=_projection(NATIONAL), profile=DIOT_2025)

    line = content.decode("utf-8").splitlines()[0]
    assert not line.endswith("|")
    assert line.split("|")[-1] == "01"  # the manifiesto


def test_rows_end_with_an_lf_and_there_is_no_header() -> None:
    content = serialize(projection=_projection(NATIONAL, WITHHOLDING_ONLY), profile=DIOT_2025)

    assert content.endswith(b"\n")
    assert not content.endswith(b"\n\n")
    assert b"\r" not in content
    lines = content.decode("utf-8").splitlines()
    assert len(lines) == 2  # two vendors, no header row
    assert lines[0].startswith("04|85|BBB010101BBB|")


def test_amounts_are_plain_whole_pesos() -> None:
    fields = _rows(serialize(projection=_projection(NATIONAL), profile=DIOT_2025))[0]

    assert fields[11] == "1000"  # tasa16_total
    assert fields[12] == "10"  # tasa16_devoluciones
    assert fields[21] == "160"  # tasa16_acred_exclusiva
    assert fields[47] == "4"  # iva_retenido
    assert "," not in "".join(fields)
    assert "." not in "".join(fields[7:53])


def test_an_absent_amount_is_a_zero_and_a_present_zero_stays_a_zero() -> None:
    fields = _rows(serialize(projection=_projection(WITHHOLDING_ONLY), profile=DIOT_2025))[0]

    assert fields[7] == "0"  # not in the row at all
    assert fields[8] == "0"
    assert fields[47] == "0"


def test_the_codes_keep_their_leading_zeroes() -> None:
    fields = _rows(serialize(projection=_projection(NATIONAL), profile=DIOT_2025))[0]

    assert fields[0] == "04"  # tipo de tercero
    assert fields[1] == "85"  # tipo de operación
    assert fields[53] == "01"  # manifiesto


def test_a_national_row_leaves_the_foreign_fields_empty() -> None:
    fields = _rows(serialize(projection=_projection(NATIONAL), profile=DIOT_2025))[0]

    assert fields[3:7] == ["", "", "", ""]


def test_a_foreign_row_carries_the_identification_the_format_requires() -> None:
    fields = _rows(serialize(projection=_projection(FOREIGN), profile=DIOT_2025))[0]

    assert fields[0] == "05"
    assert fields[1] == "02"
    assert fields[2] == ""  # no RFC for a foreign third party
    assert fields[3] == "DE123456789"
    assert fields[4] == "Beispiel Gerät GmbH"
    assert fields[5] == "DEU"
    assert fields[6] == ""
    assert fields[13] == "500"  # importacion_tangibles_total


def test_a_global_row_carries_the_generic_rfc_and_its_own_manifiesto() -> None:
    fields = _rows(serialize(projection=_projection(GLOBAL), profile=DIOT_2025))[0]

    assert fields[:3] == ["15", "87", "XAXX010101000"]
    assert fields[3:7] == ["", "", "", ""]
    assert fields[53] == "02"


def test_the_zzz_country_carries_its_jurisdiction_detail() -> None:
    other = replace(FOREIGN, pais="ZZZ", lugar_jurisdiccion="Territorio aduanero especial")
    fields = _rows(serialize(projection=_projection(other), profile=DIOT_2025))[0]

    assert fields[5] == "ZZZ"
    assert fields[6] == "Territorio aduanero especial"


# --- determinism and the file on disk ---------------------------------------------------


def test_the_same_rows_serialize_to_the_same_bytes() -> None:
    rows = (NATIONAL, WITHHOLDING_ONLY, FOREIGN)

    first = serialize(projection=_projection(*rows), profile=DIOT_2025)
    second = serialize(projection=_projection(*rows), profile=DIOT_2025)

    assert first == second
    assert b"".join(first.splitlines(keepends=True)) == first


def test_every_row_of_a_multi_vendor_month_is_fifty_four_fields(tmp_path: Path) -> None:
    content = serialize(
        projection=_projection(NATIONAL, WITHHOLDING_ONLY, FOREIGN, GLOBAL), profile=DIOT_2025
    )
    sink = FilesystemOutputSink(tmp_path)
    stored = sink.store("AAA010101AAA_DIOT_202505.txt", content)

    on_disk = (tmp_path / stored).read_bytes()
    assert on_disk == content
    parsed = _rows(on_disk)
    assert len(parsed) == 4
    assert [len(row) for row in parsed] == [FIELD_COUNT] * 4
    assert [row[2] for row in parsed] == [
        "BBB010101BBB",
        "CCC010101CCC",
        "",
        "XAXX010101000",
    ]
