"""`DIOT_2025` — the 54-field bulk-load layout for declarations from 2025 onward (§9).

Provenance. This profile is transcribed from the SAT instructive itself — *"Instructivo para el
armado del archivo de carga masiva" de la DIOT*, **Enero 2025**, section 3 ("ESPECIFICACIONES DE
LOS CAMPOS PARA CREAR EL ARCHIVO TXT, DECLARACIONES DE EJERCICIOS 2025 EN ADELANTE") — read from
the copy the SAT declaration platform serves:

https://www.sat.gob.mx/cs/Satellite?blobcol=urldata&blobkey=id&blobtable=MungoBlobs&blobwhere=1461176417476&ssbinary=true

What that document establishes, and what is therefore pinned here:

- **54 fields in five blocks** — 7 identificación (3.1) + 10 valor de los actos (3.2) + 10 IVA
  acreditable (3.3) + 20 IVA no acreditable (3.4) + 7 datos adicionales (3.5). The order below is
  the document's order.
- **the file's properties**: UTF-8 (2 "Condiciones generales": "se debe cambiar el tipo de
  codificación 'ANSI' por UTF-8"), ``|`` delimiter, no header, one row per declared third party.
- **amounts**: whole pesos, no decimal separator, no thousands separator, "Numérico máximo 14
  posiciones", "Acepta cero" (3.2–3.5).
- **the catalogs**: tipo de tercero, tipo de operación and manifiesto live in `diot.catalogs`,
  together with the complete país table from section 5.
- **the §3.6 example** (`04|02|RFC1111111XXX|||||1000|…|100|01`) is the layout's own worked row:
  54 fields, 53 delimiters, **no trailing pipe**, and ``ZZZ`` in the país column of the
  extranjero row.

Country width — the one discrepancy in the source, resolved and recorded. Section 3.1 types the
país field as *"Alfabético 2 posiciones"*, but section 5's catálogo de países and the §3.6
example both use **three** letters (`USA`, `CAN`, `DEU`, `ZZZ`). The catalog and the example are
the representation the platform actually consumes; a two-character field would truncate them, so
the field is declared ``max_length=3`` here and country codes are never shortened.

Rounding — an implementation decision, recorded as one. The 2025 instructive says only "No
permite decimales" / "Acepta cero": it states the domain, not the procedure. The convention
applied here is the conventional whole-peso rule for this declaration — fractional part
``.01``–``.50`` rounds down, ``.51``–``.99`` rounds up (nearest peso, an exact ``.50`` going
down). It is implemented explicitly with `decimal.Decimal` in `diot.render` and declared as
``AmountRounding.HALF_DOWN`` rather than left to Python's ``round()``. Because the 2025
instructive does not restate the procedure, the rule is documented here as an implementation
decision the profile carries — not as a requirement this document establishes.

`tipo_operacion_nacional` — also an implementation decision, recorded as one. The instructivo
lists five operation codes for a national provider (02 enajenación de bienes, 03 prestación de
servicios profesionales, 06 uso o goce temporal, 08 importación por transferencia virtual, 85
otros) and the *ledger* cannot tell them apart: a `GASTO`/`INVENTARIO`/`ACTIVO_FIJO` debit
carries a role, not a goods-or-services classification. Rather than invent a category the books
do not support, the profile declares the catch-all **85 (Otros)** — the catalog entry that
asserts no more than "a domestic operation". A mapping that knows the classification can refine
it per row through `DiotRow.tipo_operacion`.

Line terminator — an implementation decision as well. Neither the 2025 instructive nor its
example states a terminator (a PDF image cannot show one), so the serializer writes ``LF`` and
appends **no** trailing pipe after field 54, exactly as the example row is shown. Both choices
live in `diot.render` alone, so a future document that states otherwise changes one module and
nothing else.

What documentary verification does *not* claim: the SAT platform has not imported a file this
build produced. ``specification_verified`` means the layout is traceable to the authoritative
document above; platform acceptance is a separate, external validation.
"""

from __future__ import annotations

from typing import Final

from sat_descarga_masiva.diot.layout import (
    AmountRounding,
    DiotField,
    DiotLayoutProfile,
    FieldKind,
)

__all__ = ["DIOT_2025", "DIOT_2025_FIELDS", "MAX_TEXT", "SOURCE_DOCUMENT"]

#: The width the instructivo states for the two free-text identification fields (3.1).
MAX_TEXT: Final[int] = 300

#: The width the instructivo states for every amount field (3.2–3.5): "14 posiciones".
MAX_AMOUNT: Final[int] = 14

#: The document this profile is transcribed from, named so a reviewer can go and check it.
SOURCE_DOCUMENT: Final[str] = (
    "SAT — 'Instructivo para el armado del archivo de carga masiva' de la DIOT, Enero 2025,"
    " section 3 'ESPECIFICACIONES DE LOS CAMPOS PARA CREAR EL ARCHIVO TXT, DECLARACIONES DE"
    " EJERCICIOS 2025 EN ADELANTE' (3.1 identificación, 3.2 valor de los actos, 3.3 IVA"
    " acreditable, 3.4 IVA no acreditable, 3.5 datos adicionales, 3.6 ejemplo .txt) and section"
    " 5 'Catálogo de países'. Source: SAT blobwhere=1461176417476"
    " (sat.gob.mx/cs/Satellite?blobcol=urldata&blobkey=id&blobtable=MungoBlobs"
    "&blobwhere=1461176417476&ssbinary=true). Notes: (a) section 3.1 types the país field as"
    " 'Alfabético 2 posiciones' while section 5's catalog and the 3.6 example use three-letter"
    " codes (USA/CAN/DEU/ZZZ) — the catalog and the example win, so the field is three"
    " characters; (b) whole-peso rounding and the line terminator are NOT stated by this"
    " document: AmountRounding.HALF_DOWN and LF-with-no-trailing-pipe are recorded"
    " implementation decisions; (c) 'tipo_operacion_nacional=85' (Otros) is an implementation"
    " decision because the ledger cannot distinguish goods from services."
)


#: The amount fields, in the instructivo's order, from ordinal 8 to 53. Block boundaries are the
#: document's own: 3.2 five categories × (total, devoluciones); 3.3 five × (exclusiva,
#: proporción); 3.4 five × (proporción, requisitos, exentas, no objeto); 3.5 six amounts.
_AMOUNT_FIELDS: Final[tuple[str, ...]] = (
    # 3.2 Valor de los actos o actividades pagados (8–17)
    "norte_total",
    "norte_devoluciones",
    "sur_total",
    "sur_devoluciones",
    "tasa16_total",
    "tasa16_devoluciones",
    "importacion_tangibles_total",
    "importacion_tangibles_devoluciones",
    "importacion_intangibles_total",
    "importacion_intangibles_devoluciones",
    # 3.3 IVA acreditable (18–27)
    "norte_acred_exclusiva",
    "norte_acred_proporcion",
    "sur_acred_exclusiva",
    "sur_acred_proporcion",
    "tasa16_acred_exclusiva",
    "tasa16_acred_proporcion",
    "importacion_tangibles_acred_exclusiva",
    "importacion_tangibles_acred_proporcion",
    "importacion_intangibles_acred_exclusiva",
    "importacion_intangibles_acred_proporcion",
    # 3.4 IVA no acreditable (28–47)
    "norte_no_acred_proporcion",
    "norte_no_acred_requisitos",
    "norte_no_acred_exentas",
    "norte_no_acred_no_objeto",
    "sur_no_acred_proporcion",
    "sur_no_acred_requisitos",
    "sur_no_acred_exentas",
    "sur_no_acred_no_objeto",
    "tasa16_no_acred_proporcion",
    "tasa16_no_acred_requisitos",
    "tasa16_no_acred_exentas",
    "tasa16_no_acred_no_objeto",
    "importacion_tangibles_no_acred_proporcion",
    "importacion_tangibles_no_acred_requisitos",
    "importacion_tangibles_no_acred_exentas",
    "importacion_tangibles_no_acred_no_objeto",
    "importacion_intangibles_no_acred_proporcion",
    "importacion_intangibles_no_acred_requisitos",
    "importacion_intangibles_no_acred_exentas",
    "importacion_intangibles_no_acred_no_objeto",
    # 3.5 Datos adicionales (48–53), the six amounts before the manifiesto
    "iva_retenido",
    "importacion_exenta",
    "actos_exentos",
    "tasa_cero",
    "no_objeto_nacional",
    "no_objeto_sin_establecimiento",
)


#: The ordinal the first amount field sits at (3.2's first line).
_FIRST_AMOUNT: Final[int] = 8

#: 3.1 Datos del tercero declarado, in the instructivo's order (1–7).
_IDENTIFICATION: Final[tuple[DiotField, ...]] = (
    DiotField(1, "tipo_tercero", FieldKind.CODE, 2, required=True),
    DiotField(2, "tipo_operacion", FieldKind.CODE, 2, required=True),
    DiotField(
        3,
        "rfc",
        FieldKind.TEXT,
        13,
        conditional="obligatorio para tercero nacional y global; opcional para extranjero",
    ),
    DiotField(
        4,
        "num_id_fiscal",
        FieldKind.TEXT,
        40,
        conditional="obligatorio para tercero extranjero; vacío en los demás tipos",
    ),
    DiotField(
        5,
        "nombre_extranjero",
        FieldKind.TEXT,
        MAX_TEXT,
        conditional="obligatorio para tercero extranjero; vacío en los demás tipos",
    ),
    DiotField(
        6,
        "pais",
        FieldKind.TEXT,
        3,  # the catalog's three letters; §3.1's "2 posiciones" is the documented discrepancy
        conditional="obligatorio para tercero extranjero; vacío en los demás tipos",
    ),
    DiotField(
        7,
        "lugar_jurisdiccion",
        FieldKind.TEXT,
        MAX_TEXT,
        conditional="obligatorio cuando pais es ZZZ; vacío en cualquier otro caso",
    ),
)

#: 3.5's last field: the manifiesto closes the row (ordinal 54).
_MANIFESTO: Final[DiotField] = DiotField(54, "manifiesto", FieldKind.CODE, 2, required=True)

#: All 54 fields, in ordinal order: identificación, the amounts, the manifiesto.
DIOT_2025_FIELDS: Final[tuple[DiotField, ...]] = (
    *_IDENTIFICATION,
    *(
        DiotField(_FIRST_AMOUNT + offset, name, FieldKind.AMOUNT, MAX_AMOUNT)
        for offset, name in enumerate(_AMOUNT_FIELDS)
    ),
    _MANIFESTO,
)

#: The 2025-onward layout, verified against the SAT instructive above (§9's versioned profile).
DIOT_2025: Final[DiotLayoutProfile] = DiotLayoutProfile(
    version="2025.1",
    effective_from="2025-01",
    effective_to=None,
    field_count=54,
    encoding="utf-8",
    delimiter="|",
    fields=DIOT_2025_FIELDS,
    source_document=SOURCE_DOCUMENT,
    specification_verified=True,
    line_terminator="\n",
    amount_rounding=AmountRounding.HALF_DOWN,
    tipo_operacion_nacional="85",
)
