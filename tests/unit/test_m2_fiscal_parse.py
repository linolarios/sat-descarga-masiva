"""M2.3: SatcfdiFiscalParser (XML -> RawCfd) + build_fiscal_document pipeline."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from sat_descarga_masiva.domain.model.fiscal_document import (
    FiscalDocumentStatus,
    ParseOutcome,
)
from sat_descarga_masiva.domain.model.review import ReviewFlagType
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.fiscal.parse import build_fiscal_document
from sat_descarga_masiva.infrastructure.fiscal.satcfdi_fiscal_parser import SatcfdiFiscalParser

_FIXTURES = Path(__file__).parent.parent / "fixtures"
_SOURCE_HASH = "a" * 64
_parser = SatcfdiFiscalParser()


def _parse(name: str):
    xml = (_FIXTURES / name).read_bytes()
    return _parser.parse(xml, _SOURCE_HASH)


def _parse_build(name: str):
    raw = _parse(name)
    return raw, build_fiscal_document(raw, _SOURCE_HASH)


def test_parser_maps_core_fields_ingreso() -> None:
    raw = _parse("cfdi_ingreso_4_0.xml")
    assert raw.tipo == "I"
    assert raw.version == "4.0"
    assert raw.moneda == "MXN"
    assert raw.emisor_rfc == "AAA010101AAA"
    assert raw.receptor_rfc == "BBB010101BBB"
    assert raw.total == "116.00"
    assert raw.conceptos[0].clave_prod_serv == "01010101"
    assert raw.conceptos[0].valor_unitario == "100.00"
    assert raw.impuestos.traslados[0].impuesto == "002"
    assert raw.impuestos.total_traslados == "16.00"


def test_ingreso_builds_parsed_document() -> None:
    _, result = _parse_build("cfdi_ingreso_4_0.xml")
    assert result.outcome is ParseOutcome.PARSED
    doc = result.document
    assert doc is not None
    assert doc.total == NormalizedAmount(Decimal("116.00"))
    assert doc.status is FiscalDocumentStatus.UNKNOWN
    assert doc.source_hash == _SOURCE_HASH
    assert doc.impuestos.traslados[0].importe == NormalizedAmount(Decimal("16.00"))


def test_the_header_fecha_reaches_the_fiscal_model_as_a_calendar_date() -> None:
    """§8a/fiscal-document-fecha: the CFDI `Fecha` is preserved and dated — journals are dated
    by it."""
    raw, result = _parse_build("cfdi_ingreso_4_0.xml")
    assert (raw.fecha or "").startswith("2024-01-15T12:00:00")
    doc = result.document
    assert doc is not None
    assert doc.fecha == date(2024, 1, 15)


def test_egreso_parses_with_descuento() -> None:
    raw, result = _parse_build("cfdi_egreso_4_0.xml")
    assert raw.tipo == "E"
    assert raw.conceptos[0].descuento == "10.00"
    assert result.outcome is ParseOutcome.PARSED
    assert result.document is not None
    assert result.document.total == NormalizedAmount(Decimal("90.00"))


def test_traslado_parses() -> None:
    raw, result = _parse_build("cfdi_traslado_4_0.xml")
    assert raw.tipo == "T"
    assert result.outcome is ParseOutcome.PARSED
    assert result.document is not None
    assert result.document.total == NormalizedAmount(Decimal("100.00"))


def test_nomina_parses() -> None:
    raw, result = _parse_build("cfdi_nomina_4_0.xml")
    assert raw.tipo == "N"
    assert result.outcome is ParseOutcome.PARSED
    assert result.document is not None
    assert result.document.total == NormalizedAmount(Decimal("8500.00"))


def test_pago_receipt_xxx_header_is_not_an_unsupported_currency() -> None:
    """M2.4b: CFDI mandates Moneda=XXX on a type-P comprobante, which has no total."""
    raw, result = _parse_build("cfdi_pago_4_0.xml")
    assert raw.tipo == "P"
    assert raw.moneda == "XXX"
    assert result.outcome is ParseOutcome.PARSED
    doc = result.document
    assert doc is not None
    assert doc.total is None
    assert doc.subtotal is None
    assert doc.review_flags.has_open(ReviewFlagType.UNSUPPORTED_CURRENCY) is False


def test_unsupported_currency_eur_flags_and_nulls_total() -> None:
    raw, result = _parse_build("cfdi_eur_4_0.xml")
    assert raw.moneda == "EUR"
    assert raw.tipo_cambio == "17.8456"
    assert result.outcome is ParseOutcome.PARTIAL
    doc = result.document
    assert doc is not None
    assert doc.total is None
    assert doc.status is FiscalDocumentStatus.UNKNOWN
    assert doc.tipo_cambio == Decimal("17.8456")
    assert doc.review_flags.has_open(ReviewFlagType.UNSUPPORTED_CURRENCY) is True


def test_3_3_unsupported_returns_failed() -> None:
    raw, result = _parse_build("cfdi_ingreso_3_3.xml")
    assert raw.version == "3.3"
    assert result.outcome is ParseOutcome.FAILED
    assert result.document is None


# --- the adapter's fault contract (M2.3, §7 "a malformed document does not abort others") ---


def _header_with(**attributes: str | None) -> bytes:
    """A committed CFDI with header attributes set (or removed, when the value is ``None``)."""
    from lxml import etree

    root = etree.fromstring((_FIXTURES / "cfdi_ingreso_4_0.xml").read_bytes())
    for name, value in attributes.items():
        if value is None:
            root.attrib.pop(name, None)
        else:
            root.set(name, value)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def test_a_cfdi_without_a_fecha_is_a_parse_fault_not_a_crash() -> None:
    """``XmlParseError`` is the port's "these bytes are not a CFDI we can read" (§7).

    satcfdi raises ``KeyError`` for a missing required attribute and ``ValueError`` for an
    unparsable one. Neither may escape this adapter: the fiscal stage counts an
    ``XmlParseError`` as one failed document and keeps going, and it re-raises anything else as
    a defect — so an untranslated library fault would turn one bad document into a failed run.
    """
    import pytest

    from sat_descarga_masiva.domain.errors import XmlParseError

    with pytest.raises(XmlParseError):
        _parser.parse(_header_with(Fecha=None), _SOURCE_HASH)


def test_an_unparsable_fecha_is_a_parse_fault_that_says_why() -> None:
    """The reason travels: a counted ``failed`` document must still explain itself (§7)."""
    import pytest

    from sat_descarga_masiva.domain.errors import XmlParseError

    with pytest.raises(XmlParseError) as caught:
        _parser.parse(_header_with(Fecha="2026-13-45T99:99:99"), _SOURCE_HASH)

    assert "not readable" in str(caught.value)
    assert "month must be in 1..12" in str(caught.value), "the library's own reason survives"


def test_a_missing_attribute_is_named_in_the_refusal() -> None:
    """``KeyError`` carries the attribute's name, so the message can name it too."""
    import pytest

    from sat_descarga_masiva.domain.errors import XmlParseError

    with pytest.raises(XmlParseError) as caught:
        _parser.parse(_header_with(Fecha=None), _SOURCE_HASH)

    assert "Fecha" in str(caught.value)


def test_a_document_without_a_header_fecha_never_reaches_the_fiscal_model() -> None:
    """Belt and braces for §8a/fiscal-document-fecha: no parse, so no undated projection."""
    import pytest

    from sat_descarga_masiva.domain.errors import XmlParseError

    with pytest.raises(XmlParseError):
        build_fiscal_document(_parser.parse(_header_with(Fecha=None), _SOURCE_HASH), _SOURCE_HASH)


# --- the boundary: the library judges the bytes, our code judges nothing ---------------


def test_an_invalid_amount_is_a_parse_fault_because_satcfdi_rejects_it() -> None:
    """``Total='abc'`` is an invalid *source value*, and satcfdi refuses it.

    It refuses with ``decimal.InvalidOperation``, which is an ``ArithmeticError`` and *not* a
    ``ValueError`` — so a translation that only lists the obvious fault classes misses it and
    the document escapes as a defect. The observable consequence is the one that matters: an
    invoice with a corrupt total must be counted ``failed``, not fail its batch.
    """
    import pytest

    from sat_descarga_masiva.domain.errors import XmlParseError

    with pytest.raises(XmlParseError) as caught:
        _parser.parse(_header_with(Total="abc"), _SOURCE_HASH)

    assert "not readable" in str(caught.value)


def test_bytes_that_are_not_xml_are_a_parse_fault_too() -> None:
    """satcfdi answers unreadable bytes with ``AttributeError`` (lxml gives it no root).

    That is a statement about the *source document*, and it is how every other adapter here
    treats it (``satcfdi_signature_verifier`` and ``xml_header_month`` both absorb a
    ``XMLSyntaxError``): bytes that are not a CFDI are a document outcome, never a crash.
    """
    import pytest

    from sat_descarga_masiva.domain.errors import XmlParseError

    with pytest.raises(XmlParseError):
        _parser.parse(b"<cfdi:Comprobante TipoDeComprobante='I'", _SOURCE_HASH)


def test_a_valueerror_from_our_own_mapping_propagates_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bug in *our* helpers is a defect: it must never be dressed as a bad document.

    ``_text`` is this module's own conversion, and nothing below the library call may be
    wrapped: a ``ValueError`` from here is the application's, so it travels untouched and the
    orchestrator persists the run as failed (§7).
    """
    from sat_descarga_masiva.infrastructure.fiscal import satcfdi_fiscal_parser as module

    def boom(value: object | None) -> str | None:
        raise ValueError("bug en _text")

    monkeypatch.setattr(module, "_text", boom)

    with pytest.raises(ValueError, match="bug en _text"):
        _parser.parse((_FIXTURES / "cfdi_ingreso_4_0.xml").read_bytes(), _SOURCE_HASH)


def test_a_typeerror_from_our_own_mapping_propagates_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same rule, the other class the old broad handler swallowed."""
    from sat_descarga_masiva.infrastructure.fiscal import satcfdi_fiscal_parser as module

    def boom(node: object) -> object:
        raise TypeError("bug en _concepto")

    monkeypatch.setattr(module, "_concepto", boom)

    with pytest.raises(TypeError, match="bug en _concepto"):
        _parser.parse((_FIXTURES / "cfdi_ingreso_4_0.xml").read_bytes(), _SOURCE_HASH)


def test_an_xml_parse_error_from_our_helpers_is_not_double_wrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one exception our helpers own keeps its identity: no re-wrapping, no lost chain."""
    from sat_descarga_masiva.domain.errors import XmlParseError
    from sat_descarga_masiva.infrastructure.fiscal import satcfdi_fiscal_parser as module

    def boom(node: object, what: str) -> object:
        raise XmlParseError(f"CFDI node {what!r} is not an element")

    monkeypatch.setattr(module, "_map", boom)

    with pytest.raises(XmlParseError) as caught:
        _parser.parse((_FIXTURES / "cfdi_ingreso_4_0.xml").read_bytes(), _SOURCE_HASH)

    assert "is not an element" in str(caught.value)
    assert caught.value.__cause__ is None
