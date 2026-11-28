"""T4c Phase A: the source spelling a tax validation reads must survive the build.

The SAT technical rule bounds `Importe` with an interval derived from how many decimals the
source wrote for `Base`, so a `NormalizedAmount` cannot answer it: `100.00` and `100.0000`
normalize alike. The exact source text is therefore preserved beside the normalized amount, and
every existing normalized monetary field stays exactly what it was, so no accounting rule and no
journal shape changes. Malformed numeric text is still the existing parse boundary to judge.
"""

from decimal import Decimal
from pathlib import Path

import pytest

from sat_descarga_masiva.domain.model.raw_cfd import (
    RawCfd,
    RawConcepto,
    RawDoctoRelacionado,
    RawImpuestos,
    RawImpuestosDR,
    RawPago,
    RawPagos20,
    RawTraslado,
    RawTrasladoDR,
)
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.fiscal.parse import build_fiscal_document
from sat_descarga_masiva.infrastructure.fiscal.satcfdi_fiscal_parser import SatcfdiFiscalParser

_FIXTURES = Path(__file__).parent.parent / "fixtures"
_SOURCE_HASH = "a" * 64
_UUID = "123E4567-E89B-12D3-A456-426614174000"

_parser = SatcfdiFiscalParser()


def _document(traslado: RawTraslado):
    raw = RawCfd(
        tipo="I",
        version="4.0",
        moneda="MXN",
        tipo_cambio=None,
        emisor_rfc="AAA010101AAA",
        receptor_rfc="BBB010101BBB",
        conceptos=(RawConcepto("01010101", "1", "100.00", "100.00", None),),
        impuestos=RawImpuestos(traslados=(traslado,), total_traslados="16.00"),
        total="116.00",
        uuid=_UUID,
        subtotal="100.00",
        fecha="2024-01-15T12:00:00+00:00",
        metodo_pago="PUE",
    )
    result = build_fiscal_document(raw, _SOURCE_HASH)
    assert result.document is not None
    return result.document


def _rep_document(traslado_dr: RawTrasladoDR):
    raw = RawCfd(
        tipo="P",
        version="4.0",
        moneda="XXX",
        tipo_cambio=None,
        emisor_rfc="AAA010101AAA",
        receptor_rfc="BBB010101BBB",
        conceptos=(RawConcepto("84111506", "1", "0", "0", None),),
        impuestos=RawImpuestos(),
        total="0",
        uuid=_UUID,
        subtotal="0",
        fecha="2024-01-15T12:00:00+00:00",
        pagos=RawPagos20(
            version="2.0",
            pagos=(
                RawPago(
                    fecha_pago="2024-02-10T10:30:00+00:00",
                    forma_de_pago_p="03",
                    moneda_p="MXN",
                    monto="116.00",
                    doctos_relacionados=(
                        RawDoctoRelacionado(
                            id_documento="33333333-3333-3333-3333-333333333333",
                            moneda_dr="MXN",
                            num_parcialidad="1",
                            imp_saldo_ant="116.00",
                            imp_pagado="116.00",
                            imp_saldo_insoluto="0.00",
                            objeto_imp_dr="02",
                            impuestos_dr=RawImpuestosDR(traslados_dr=(traslado_dr,)),
                        ),
                    ),
                ),
            ),
        ),
    )
    result = build_fiscal_document(raw, _SOURCE_HASH)
    assert result.document is not None
    assert result.document.pagos is not None
    return result.document


# --- document-level evidence -------------------------------------------------------


@pytest.mark.parametrize("written", ("100", "100.0", "100.00", "100.0000"))
def test_the_document_traslado_base_is_preserved_exactly_as_written(written: str) -> None:
    document = _document(RawTraslado("002", "Tasa", "0.16", "16.00", written))
    assert document.impuestos.traslados[0].base_text == written


def test_four_write_precisions_of_one_base_stay_distinguishable() -> None:
    spellings = [
        _document(RawTraslado("002", "Tasa", "0.16", "16.00", written))
        .impuestos.traslados[0]
        .base_text
        for written in ("100", "100.0", "100.00", "100.0000")
    ]
    assert spellings == ["100", "100.0", "100.00", "100.0000"]
    assert len(set(spellings)) == 4


@pytest.mark.parametrize("written", ("16", "16.0", "16.00", "16.0000"))
def test_the_document_traslado_importe_is_preserved_exactly_as_written(written: str) -> None:
    document = _document(RawTraslado("002", "Tasa", "0.16", written, "100.00"))
    assert document.impuestos.traslados[0].importe_text == written


def test_preserving_the_source_text_leaves_the_normalized_amount_untouched() -> None:
    document = _document(RawTraslado("002", "Tasa", "0.16", "16.0000", "100.0000"))
    traslado = document.impuestos.traslados[0]
    assert traslado.importe == NormalizedAmount(Decimal("16.0000"))
    assert (traslado.base_text, traslado.importe_text) == ("100.0000", "16.0000")


# --- REP evidence ------------------------------------------------------------------


def _first_traslado_dr(document):
    docto = document.pagos.pagos[0].doctos_relacionados[0]
    assert docto.impuestos_dr is not None
    return docto.impuestos_dr.traslados_dr[0]


@pytest.mark.parametrize("written", ("50", "50.0", "50.00", "50.0000"))
def test_the_rep_base_dr_is_preserved_exactly_as_written(written: str) -> None:
    document = _rep_document(RawTrasladoDR(written, "002", "Tasa", "0.16", "8.00"))
    assert _first_traslado_dr(document).base_dr_text == written


@pytest.mark.parametrize("written", ("8", "8.0", "8.00", "8.0000"))
def test_the_rep_importe_dr_is_preserved_exactly_as_written(written: str) -> None:
    document = _rep_document(RawTrasladoDR("50.00", "002", "Tasa", "0.16", written))
    assert _first_traslado_dr(document).importe_dr_text == written


# --- the boundary the evidence crosses ---------------------------------------------


def test_the_parser_reads_the_document_traslado_base_off_the_xml() -> None:
    raw = _parser.parse((_FIXTURES / "cfdi_ingreso_4_0.xml").read_bytes(), _SOURCE_HASH)
    assert raw.impuestos.traslados[0].base == "100.00"


def test_the_built_document_keeps_what_the_xml_wrote_for_base_and_importe() -> None:
    raw = _parser.parse((_FIXTURES / "cfdi_ingreso_4_0.xml").read_bytes(), _SOURCE_HASH)
    result = build_fiscal_document(raw, _SOURCE_HASH)
    assert result.document is not None
    traslado = result.document.impuestos.traslados[0]
    assert (traslado.base_text, traslado.importe_text) == ("100.00", "16.00")
