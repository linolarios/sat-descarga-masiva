"""PdfCsfParser — extracts normalized CsfData from a real constancia PDF (M2.2)."""

from __future__ import annotations

import re
from datetime import date
from io import BytesIO

from pypdf import PdfReader

from sat_descarga_masiva.domain.errors import CsfParseError
from sat_descarga_masiva.domain.model.contributor import (
    ObligacionFiscal,
    PersonaTipo,
    RegimenFiscal,
    SituacionFiscal,
)
from sat_descarga_masiva.domain.model.csf import CsfData
from sat_descarga_masiva.domain.model.value_objects import Rfc

_RFC = re.compile(r"RFC:\s*([A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3})", re.IGNORECASE)
_PERSONA = re.compile(r"Persona:\s*(Persona Física|Persona Moral)", re.IGNORECASE)
_SITUACION = re.compile(r"Situación Fiscal:\s*(.+)", re.IGNORECASE)
_NOMBRE = re.compile(r"(?:Denominación o Razón Social|Razón Social|Nombre):\s*(.+)", re.IGNORECASE)
_FECHA = re.compile(r"Fecha Inicio de Operaciones:\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)

#: The régime field's label, counted over the whole text: §7a requires exactly one.
_REGIMEN_LABEL = re.compile(r"Régimen Fiscal:", re.IGNORECASE)

#: The obligation-list field: optional, at most one occurrence, items separated by `;`.
_OBLIGACIONES_LABEL = re.compile(r"Obligaciones:", re.IGNORECASE)

#: The postal-code field: optional, at most one occurrence, value carried verbatim.
_CODIGO_POSTAL_LABEL = re.compile(r"Código Postal:", re.IGNORECASE)

#: One obligation item: SAT's own code, whitespace, then the description §7a keeps verbatim.
_OBLIGACION_VALUE = re.compile(r"^(\d+)\s+(\S.*)$")

#: Where a CSF field starts: a label — an upper-case-initial token of at most 60
#: characters, closed by `:` — that does not continue a word. pypdf's output is not a
#: layout (its whitespace crosses line breaks), so an unbounded description swallows
#: whatever field follows it (§7a: "description spilling into the next CSF field").
_FIELD_LABEL = re.compile(r"(?<![\w])[A-ZÁÉÍÓÚÜÑ][^:\n]{0,60}:")

#: One régime value: SAT's optional 3-digit code, then the description the constancia prints.
#: The real CSF (2022+ layout, page 2 ``Regímenes`` table) prints **only the description**
#: ("Régimen de Sueldos y Salarios e Ingresos Asimilados a Salarios"), so the code is
#: optional here. When it is absent the description is still determinate; the domain keeps
#: the code empty rather than inventing one, and the régime is never silently dropped.
_REGIMEN_VALUE = re.compile(r"^(?:(\d{3})\s*[-–]\s*)?(\S.*)$")

#: One obligation item: SAT's code is optional for the same reason — the real table prints
#: "Declaración anual de ISR. Personas Físicas." with no code in the description column.
_OBLIGACION_VALUE = re.compile(r"^(?:(\d+)\s+)?(\S.*)$")

_SITUACION_MAP = {
    "activo": SituacionFiscal.ACTIVO,
    "suspendido": SituacionFiscal.SUSPENDIDO,
    "cancelado": SituacionFiscal.CANCELADO,
}


class PdfCsfParser:
    """Implements application.ports.csf.CSFParser over a real PDF via pypdf."""

    def parse(self, pdf_bytes: bytes) -> CsfData:
        try:
            reader = PdfReader(BytesIO(pdf_bytes))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            raise CsfParseError("constancia PDF could not be read") from exc
        return _to_csf_data(_normalise(text))


#: The real CSF's own wording, normalised into the labelled lines the field readers below
#: already understand. Two page layouts exist in the wild — the labelled one this module was
#: written against, and the one the SAT portal actually prints — and **both** must parse:
#: the accountant's document is not "invalid" because it differs from a fixture.
_PERSONA_EVIDENCE = re.compile(r"Nombre\s*\(s\)|Primer Apellido|Segundo Apellido", re.IGNORECASE)
_RAZON = re.compile(r"Nombre,\s*denominaci[oó]n o raz[oó]n social\s*\n+\s*(.+)", re.IGNORECASE)
_ESTATUS = re.compile(r"Estatus en el padr[oó]n:\s*(\w+)", re.IGNORECASE)
_REGIMENES_HEADING = re.compile(r"^Reg[ií]menes:\s*$", re.IGNORECASE | re.MULTILINE)


def _normalise(text: str) -> str:
    """Add the labelled lines the readers expect, derived from the real document's layout.

    Nothing is *invented*: every added line restates a fact the document already prints in
    another shape — the persona type from the presence of given names (or their absence), the
    situación from ``Estatus en el padrón``, the razón social from its own heading, and the
    régime from the row under the plural ``Regímenes`` heading on page 2.
    """
    extra: list[str] = []
    if _PERSONA.search(text) is None:
        if _PERSONA_EVIDENCE.search(text):
            extra.append("Persona: Persona Física")
        elif _RAZON.search(text) or _NOMBRE.search(text):
            extra.append("Persona: Persona Moral")
    if _SITUACION.search(text) is None:
        estatus = _ESTATUS.search(text)
        if estatus is not None:
            extra.append(f"Situación Fiscal: {estatus.group(1).capitalize()}")
    if _NOMBRE.search(text) is None:
        razon = _RAZON.search(text)
        if razon is not None:
            extra.append(f"Denominación o Razón Social: {razon.group(1).strip()}")
    if _REGIMEN_LABEL.search(text) is None:
        regimen = _regimen_from_table(text)
        if regimen is not None:
            extra.append(f"Régimen Fiscal: {regimen}")
    return text + ("\n" + "\n".join(extra) if extra else "")


def _regimen_from_table(text: str) -> str | None:
    """The description row under ``Regímenes:`` — skipping the column header and its dates."""
    heading = _REGIMENES_HEADING.search(text)
    if heading is None:
        return None
    for line in text[heading.end() :].splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        lowered = candidate.casefold()
        if lowered.startswith("régimen") and "fecha" in lowered:
            continue  # the table's own column header
        if "fecha inicio" in lowered or "fecha fin" in lowered:
            continue
        if re.fullmatch(r"[\d/\-]{6,}", candidate):  # a bare date cell
            continue
        # pypdf often keeps the table's date cell on the same line as the description
        # ("Régimen de Sueldos … 12/08/2014"): the date is a column, not part of the régime.
        candidate = re.sub(r"\s+\d{2}/\d{2}/\d{4}\s*$", "", candidate)
        candidate = re.sub(r"\s+\d{4}-\d{2}-\d{2}\s*$", "", candidate)
        return candidate.strip()
    return None


def _to_csf_data(text: str) -> CsfData:
    rfc_match = _RFC.search(text)
    persona_match = _PERSONA.search(text)
    situacion_match = _SITUACION.search(text)
    if rfc_match is None:
        raise CsfParseError("RFC not found in constancia")
    if persona_match is None:
        raise CsfParseError("contributor type (Persona) not found in constancia")
    regimen_fiscal = _regimen_fiscal(text)
    if situacion_match is None:
        raise CsfParseError("Situación Fiscal not found in constancia")
    nombre_match = _NOMBRE.search(text)
    fecha_match = _FECHA.search(text)
    persona = persona_match.group(1).strip().lower()
    situacion = _SITUACION_MAP.get(situacion_match.group(1).strip().lower())
    if situacion is None:
        raise CsfParseError("unknown Situación Fiscal value")
    return CsfData(
        rfc=Rfc(rfc_match.group(1)),
        nombre=nombre_match.group(1).strip() if nombre_match else "",
        persona_tipo=PersonaTipo.FISICA if persona == "persona física" else PersonaTipo.MORAL,
        regimen_fiscal=regimen_fiscal,
        situacion_fiscal=situacion,
        fecha_inicio_operaciones=date.fromisoformat(fecha_match.group(1)) if fecha_match else None,
        obligaciones=_obligaciones(text),
        codigo_postal=_codigo_postal(text),
    )


def _field_value(text: str, label: re.Pattern[str], *, field: str) -> str | None:
    """The whole field-bounded value of `label`, or `None` when the field is absent.

    Zero occurrences mean the constancia does not carry this field: that decision
    belongs to the caller, so absence is reported as `None`. More than one
    occurrence is never resolved by taking one of them — §7a's rule for the régime
    applies to every such field, because which occurrence is current cannot be
    determined from the text alone. The value is bounded to the field by
    `_FIELD_LABEL` and flattened onto one line, since pypdf's whitespace crosses
    line breaks.
    """
    ends = [match.end() for match in label.finditer(text)]
    if not ends:
        return None
    if len(ends) > 1:
        raise CsfParseError(
            f"{field} appears {len(ends)} times in constancia: "
            "which occurrence is current cannot be determined"
        )
    boundary = _FIELD_LABEL.search(text, ends[0])
    return " ".join(text[ends[0] : None if boundary is None else boundary.start()].split())


def _obligaciones(text: str) -> tuple[ObligacionFiscal, ...]:
    """The obligation list of `text`, or `()` when the constancia carries none (D4).

    The three locked decisions are visible here and nowhere else: the code is kept
    exactly as SAT prints it (no padding, no sorting, no reconstruction), the
    description is kept verbatim — punctuation included — and the items stay in the
    constancia's order. The separator is `;`, and only the single empty segment a
    field-final `;` produces is ignored: any other empty or unreadable segment
    fails the whole field, so an obligation list is never silently shortened.
    Recognition of a code's *meaning* stays with whoever consumes it (D2).
    """
    value = _field_value(text, _OBLIGACIONES_LABEL, field="Obligaciones")
    if value is None:
        return ()
    if not value:
        raise CsfParseError("Obligaciones is empty")
    segments = [segment.strip() for segment in value.split(";")]
    if segments[-1] == "":
        segments.pop()
    obligaciones = []
    for segment in segments:
        lines = _obligation_lines(segment)
        if not lines:
            # An empty or table-only segment would silently shorten the list; refuse instead.
            raise CsfParseError(f"Obligaciones item is empty: {segment!r}")
        for line in lines:
            if line.isdigit():
                raise CsfParseError(f"Obligaciones item has no description: {line!r}")
            match = _OBLIGACION_VALUE.match(line)
            if match is None:  # pragma: no cover - any non-empty text matches
                raise CsfParseError(
                    f"Obligaciones item is not a code and a description: {segment!r}"
                )
            obligaciones.append(ObligacionFiscal(match.group(1) or "", match.group(2).strip()))
    if not obligaciones:
        raise CsfParseError("Obligaciones is empty")
    return tuple(obligaciones)


#: The parts of a constancia's obligation *table* that are not obligations: the column
#: header, the due-date sentence and a bare date. The real document prints all three under
#: ``Obligaciones:``, and keeping them would turn a table into a fake obligation.
_OBLIGATION_NOISE = (
    "descripción de la obligación",
    "a más tardar",
)


def _obligation_lines(segment: str) -> tuple[str, ...]:
    """The obligation lines of one table cell, with SAT's header/due-date rows removed.

    pypdf does not always honour the table's line breaks — a generated PDF can flatten the
    whole cell onto one line — so the noise is removed by *content*, not by line: the column
    header, the "A más tardar…" due-date sentence and bare dates are phrases, and what is
    left is the obligations themselves.
    """
    text = segment
    text = re.sub(
        r"Descripci[oó]n de la Obligaci[oó]n"
        r"(?:\s*\|\s*(?:Descripci[oó]n Vencimiento|Fecha Inicio|Fecha Fin))+",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"A m[aá]s tardar[^.\n]*\.", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b\d{2}/\d{2}/\d{4}\b", " ", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text)
    kept: list[str] = []
    for line in text.splitlines():
        candidate = " ".join(line.split())
        if candidate:
            kept.append(candidate)
    return tuple(kept)


def _codigo_postal(text: str) -> str | None:
    """The postal code of `text`, or `None` when the constancia carries none (D6).

    Verbatim: an identity fact, not an address. Nothing here validates, formats or
    expands it, and a present-but-empty field is a parse failure rather than a value.
    """
    value = _field_value(text, _CODIGO_POSTAL_LABEL, field="Código Postal")
    if value is None:
        return None
    if not value:
        raise CsfParseError("Código Postal is empty")
    return value


def _regimen_fiscal(text: str) -> RegimenFiscal:
    """The single determinate régime occurrence of `text`, or a `CsfParseError` (§7a).

    "Determinate" is parsing confidence, not recognition: exactly one occurrence with a
    non-empty description bound to it. The code is *optional* because the real CSF's
    ``Regímenes`` table prints only the description; an absent code is kept empty rather
    than invented, and an *unknown* code stays acceptable (M2 keeps no SAT catalog).
    """
    value = _field_value(text, _REGIMEN_LABEL, field="Régimen Fiscal")
    if value is None:
        raise CsfParseError("Régimen Fiscal not found in constancia")
    # A *code-shaped* value still has to be a well-formed code: `61 - Foo`, `0612 - Foo` and a
    # bare `612` are malformed codes, not descriptions. Only a value that is not code-shaped
    # (the real CSF prints just the description) is read as the description itself.
    if _CODE_SHAPED.match(value):
        match = _REGIMEN_VALUE.match(value)
        if match is None or match.group(1) is None:
            raise CsfParseError(
                f"Régimen Fiscal is not a 3-digit code followed by a description: {value!r}"
            )
    else:
        if value.isdigit():
            raise CsfParseError("Régimen Fiscal description is empty")
        match = _REGIMEN_VALUE.match(value)
        if match is None:  # pragma: no cover - the pattern matches any non-empty text
            raise CsfParseError(f"Régimen Fiscal is not a code and a description: {value!r}")
    description = match.group(2).strip()
    if not description:
        raise CsfParseError("Régimen Fiscal description is empty")
    return RegimenFiscal(match.group(1) or "", description)


#: A régime value that *begins* like a SAT code. Whatever follows must then be a real code
#: plus a description; a value that does not begin this way is a description (real CSF).
_CODE_SHAPED = re.compile(r"^\d+\s*[-–]")
