"""P0: the parser must read the **real** two-page SAT constancia, not only the fixture.

The provided document has a different layout from the synthetic one this parser was written
against: page 1 is the *Cédula de Identificación Fiscal* (RFC repeated, no ``Persona:`` line,
no ``Situación Fiscal:`` line, ``Nombre, denominación o razón social`` on its own line,
``Estatus en el padrón``), and page 2 carries ``Regímenes`` and ``Obligaciones`` as tables
with **no numeric codes**.

This module builds a redacted, synthetic PDF with that structure (no personal data) and
asserts every field the accountant must see. It is the regression the real document needs.
"""

from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate

from sat_descarga_masiva.domain.model.contributor import PersonaTipo, SituacionFiscal
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.csf.pdf_parser import PdfCsfParser

RFC = "LALL850711DU2"
NAME = "PRUEBA PERSONA FISICA"

PAGE_1 = [
    "CÉDULA DE IDENTIFICACIÓN FISCAL",
    RFC,
    "Registro Federal de Contribuyentes",
    "CONSTANCIA DE SITUACIÓN FISCAL",
    "Lugar y Fecha de Emisión",
    "CIUDAD DE MÉXICO A 01 DE ENERO DE 2025",
    RFC,
    "Nombre, denominación o razón social",
    NAME,
    "idCIF: 12345678901",
    "Datos de Identificación del Contribuyente:",
    f"RFC: {RFC}",
    "CURP: LALL850711HDFXXX01",
    "Nombre (s): LUIS",
    "Primer Apellido: LARIOS",
    "Segundo Apellido: LOPEZ",
    "Fecha inicio de operaciones: 01/01/2020",
    "Estatus en el padrón: ACTIVO",
    "Fecha de último cambio de estado: 01/01/2020",
    "Nombre Comercial: PRUEBA",
    "Datos del domicilio registrado",
    "Código Postal: 01000",
]

PAGE_2 = [
    "Actividades Económicas:",
    "Orden | Actividad Económica | Porcentaje | Fecha Inicio | Fecha Fin",
    "1 | Asalariado | 100 | 01/01/2020 |",
    "Regímenes:",
    "Régimen | Fecha Inicio | Fecha Fin",
    "Régimen de Sueldos y Salarios e Ingresos Asimilados a Salarios",
    "01/01/2020",
    "Obligaciones:",
    "Descripción de la Obligación | Descripción Vencimiento | Fecha Inicio | Fecha Fin",
    "Declaración anual de ISR. Personas Físicas.",
    "A más tardar el 30 de abril del ejercicio siguiente.",
    "01/01/2020",
]


def _two_page_pdf(tmp_path: Path) -> bytes:
    out = tmp_path / "carta_situacion_fiscal.pdf"
    style = getSampleStyleSheet()["Normal"]
    story = [Paragraph(line, style) for line in PAGE_1]
    story.append(PageBreak())
    story += [Paragraph(line, style) for line in PAGE_2]
    SimpleDocTemplate(str(out), pagesize=letter).build(story)
    return out.read_bytes()


def test_the_real_two_page_layout_is_parsed(tmp_path: Path) -> None:
    csf = PdfCsfParser().parse(_two_page_pdf(tmp_path))

    assert csf.rfc == Rfc(RFC), "the RFC repeated on page 1 is still one taxpayer"
    assert csf.nombre == NAME
    assert csf.persona_tipo is PersonaTipo.FISICA, "given names are the document's evidence"
    assert csf.situacion_fiscal is SituacionFiscal.ACTIVO, "from Estatus en el padrón"
    # Page 2's table prints the description without a code: keep it, never invent one.
    assert csf.regimen_fiscal.description == (
        "Régimen de Sueldos y Salarios e Ingresos Asimilados a Salarios"
    )
    assert csf.regimen_fiscal.code == ""
    assert [obligation.description for obligation in csf.obligaciones] == [
        "Declaración anual de ISR. Personas Físicas."
    ]
    assert csf.obligaciones[0].code == ""
    assert csf.codigo_postal == "01000"


def test_a_moral_taxpayer_is_recognised_without_a_persona_label(tmp_path: Path) -> None:
    """The absence of given names is the document's own evidence for a moral person."""
    out = tmp_path / "moral.pdf"
    style = getSampleStyleSheet()["Normal"]
    lines = [
        line
        for line in PAGE_1
        if not line.startswith(("Nombre (s)", "Primer Apellido", "Segundo Apellido"))
    ]
    story = [Paragraph(line, style) for line in lines]
    story.append(PageBreak())
    story += [Paragraph(line, style) for line in PAGE_2]
    SimpleDocTemplate(str(out), pagesize=letter).build(story)

    csf = PdfCsfParser().parse(out.read_bytes())

    assert csf.persona_tipo is PersonaTipo.MORAL
    assert csf.nombre == NAME
