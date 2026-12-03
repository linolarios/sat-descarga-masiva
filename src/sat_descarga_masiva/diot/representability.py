"""§9's representability gate: what a `DiotLayoutProfile` can and cannot hold.

§9 is unambiguous — *the tool never writes a ``.txt`` containing a value the active profile
cannot represent* — and the consequence is that every check lives here, before a byte is
encoded. Three kinds of condition are checked, and each refusal carries a stable code so a
reviewer can act on it without reading the message:

- **the profile's own state**: is the layout traceable to an authoritative document, and is it in
  effect for this period?
- **the row's identification block** (fields 1–7 and 54): the closed catalogs of §3.1/§3.5, the
  RFC rules, and the *conditional* obligations the instructivo attaches to the third-party type
  (a foreign vendor must carry an id, a name and a country from the catalog; ``ZZZ`` must carry
  its jurisdiction detail and nothing else may; a national or global vendor must leave 4–7
  empty).
- **the row's amounts** (fields 8–53): finite, non-negative, whole-peso, at most 14 digits, plus
  the two arithmetic relations the instructivo states between them — devoluciones "igual o menor
  que" their valor total, and an IVA acreditable figure only where its valor total "es mayor a
  cero".

Nothing is coerced: an unrepresentable value is refused, never rounded, truncated or blanked to
zero, and the profile's ``amount_rounding`` decides only *how* a value that needs rounding is
expressed — never whether an unstated rounding rule may be invented.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_DOWN, ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Final

from sat_descarga_masiva.diot.catalogs import (
    COUNTRIES,
    COUNTRY_OTHER,
    GLOBAL_RFC,
    MANIFIESTOS,
    OPERATIONS_BY_THIRD_PARTY,
    THIRD_PARTY_EXTRANJERO,
    THIRD_PARTY_GLOBAL,
    THIRD_PARTY_TYPES,
)
from sat_descarga_masiva.diot.layout import (
    MAX_AMOUNT_DIGITS,
    AmountRounding,
    DiotLayoutProfile,
    FieldKind,
)
from sat_descarga_masiva.diot.projection import DiotProjection, DiotRow
from sat_descarga_masiva.diot.validation import DiotFindingCode
from sat_descarga_masiva.domain.model.finding import Finding
from sat_descarga_masiva.domain.model.value_objects import Rfc

__all__ = [
    "DiotRefusalCode",
    "amount_text",
    "identification_values",
    "refusals",
    "rounded_pesos",
]

#: The quantum a whole-peso field is expressed in.
_ONE_PESO: Final[Decimal] = Decimal("1")

#: The `Decimal` rounding each declared convention means. `round()` is deliberately not used:
#: its tie behaviour is float-derived and is not the peso convention the profile names.
_ROUNDING: Final[dict[AmountRounding, str]] = {
    AmountRounding.HALF_DOWN: ROUND_HALF_DOWN,
    AmountRounding.HALF_UP: ROUND_HALF_UP,
    AmountRounding.TRUNCATE: ROUND_DOWN,
}

#: §3.2: each ``devoluciones`` field "debe ser igual o menor que el valor del campo anterior".
_DEVOLUCIONES_OF: Final[dict[str, str]] = {
    "norte_devoluciones": "norte_total",
    "sur_devoluciones": "sur_total",
    "tasa16_devoluciones": "tasa16_total",
    "importacion_tangibles_devoluciones": "importacion_tangibles_total",
    "importacion_intangibles_devoluciones": "importacion_intangibles_total",
}

#: §3.3: an acreditable figure is entered only where its own ``valor total`` "es mayor a cero".
_ACREDITABLE_OF: Final[dict[str, str]] = {
    "norte_acred_exclusiva": "norte_total",
    "norte_acred_proporcion": "norte_total",
    "sur_acred_exclusiva": "sur_total",
    "sur_acred_proporcion": "sur_total",
    "tasa16_acred_exclusiva": "tasa16_total",
    "tasa16_acred_proporcion": "tasa16_total",
    "importacion_tangibles_acred_exclusiva": "importacion_tangibles_total",
    "importacion_tangibles_acred_proporcion": "importacion_tangibles_total",
    "importacion_intangibles_acred_exclusiva": "importacion_intangibles_total",
    "importacion_intangibles_acred_proporcion": "importacion_intangibles_total",
}

#: The draft's own findings that make the *file* unwritable, not merely reviewable (§9).
#:
#: Each of these says the same thing in a different way: a value this month's ledger holds cannot
#: be assigned to a supported DIOT field without inventing a tax treatment (an IEPS receipt, a
#: funded base nobody can classify, a posting with no vendor, or a draft that does not reconcile
#: with the ledger). §9's answer to all four is "marked for review **and** no file is emitted".
_BLOCKING_DRAFT_CODES: Final[frozenset[str]] = frozenset(
    {
        DiotFindingCode.CLASSIFICATION_UNRESOLVED.value,
        DiotFindingCode.IEPS_NOT_REPRESENTABLE.value,
        DiotFindingCode.ENTRY_WITHOUT_DOCUMENT.value,
        DiotFindingCode.LEDGER_MISMATCH.value,
    }
)


class DiotRefusalCode(StrEnum):
    """Why no file was emitted — one stable code per condition (§9).

    ``PROFILE_UNVERIFIED`` is not a defect: it is the honest state of a layout nobody can trace
    to an authoritative document, and it is the code that keeps this build from claiming a SAT
    file it cannot back up. The rest are value-level refusals, each naming what is wrong with
    the row rather than restating it in prose a caller would have to parse.

    Values are data (a refusal reason a human reads and a test pins), so an existing value is
    never renamed.
    """

    PROFILE_UNVERIFIED = "diot_profile_unverified"
    LAYOUT_NOT_IN_EFFECT = "diot_layout_not_in_effect"
    ROUNDING_UNCONFIRMED = "diot_rounding_unconfirmed"
    OPERATION_UNRESOLVED = "diot_operation_unresolved"
    OPERATION_NOT_ALLOWED = "diot_operation_not_allowed"
    VALUE_UNREPRESENTABLE = "diot_value_unrepresentable"
    VALUE_NOT_ALLOWED = "diot_value_not_allowed"
    NON_FINITE_AMOUNT = "diot_non_finite_amount"
    INVALID_THIRD_PARTY_TYPE = "diot_invalid_third_party_type"
    INVALID_RFC = "diot_invalid_rfc"
    MISSING_FOREIGN_IDENTIFICATION = "diot_missing_foreign_identification"
    MISSING_FOREIGN_NAME = "diot_missing_foreign_name"
    MISSING_COUNTRY = "diot_missing_country"
    INVALID_COUNTRY = "diot_invalid_country"
    MISSING_JURISDICTION = "diot_missing_jurisdiction"
    INVALID_MANIFESTO = "diot_invalid_manifesto"
    DEVOLUCIONES_EXCEED_TOTAL = "diot_devoluciones_exceed_total"
    ACREDITABLE_WITHOUT_TOTAL = "diot_acreditable_without_total"


def refusals(*, projection: DiotProjection, profile: DiotLayoutProfile) -> tuple[Finding, ...]:
    """Every reason this draft cannot be written under this profile, in a fixed order.

    Profile-level reasons come first because they make the row-level ones unavoidable: an
    unverified layout refuses whatever the rows say, and saying so once is clearer than
    repeating it per vendor.
    """
    findings: list[Finding] = []
    if not profile.specification_verified:
        findings.append(
            Finding(
                code=DiotRefusalCode.PROFILE_UNVERIFIED.value,
                subject=profile.version,
                detail=(
                    "this layout was not established from an authoritative SAT document"
                    f" ({profile.source_document}), so §9's gate emits no file"
                ),
            )
        )
    if not profile.covers(projection.period):
        findings.append(
            Finding(
                code=DiotRefusalCode.LAYOUT_NOT_IN_EFFECT.value,
                subject=projection.period,
                detail=(
                    f"profile {profile.version} is in effect from {profile.effective_from}"
                    f" to {profile.effective_to or 'open'}, so it does not cover this period"
                ),
            )
        )
    for row in projection.rows:
        findings.extend(_row_refusals(row, profile))
    findings.extend(
        finding for finding in projection.findings if finding.code in _BLOCKING_DRAFT_CODES
    )
    return tuple(findings)


def identification_values(row: DiotRow, profile: DiotLayoutProfile) -> dict[str, str]:
    """The row's non-amount fields, in the layout's own names.

    The only defaults are the two the *profile* establishes: a row that states no operation code
    takes the profile's declared national code, and a row that states none of its own fields
    carries the catalogs' national third party. Everything else is the row's own value, blank if
    blank — a blank is a fact here, not a gap to fill.
    """
    return {
        "tipo_tercero": row.tipo_tercero,
        "tipo_operacion": row.tipo_operacion or profile.tipo_operacion_nacional or "",
        "rfc": row.vendor_rfc,
        "num_id_fiscal": row.num_id_fiscal,
        "nombre_extranjero": row.nombre_extranjero,
        "pais": row.pais,
        "lugar_jurisdiccion": row.lugar_jurisdiccion,
        "manifiesto": row.manifiesto,
    }


def rounded_pesos(value: Decimal, rounding: AmountRounding | None) -> Decimal | None:
    """The whole-peso value, or ``None`` when a rule is needed and none is declared.

    ``None`` is the honest answer for a fractional amount under a profile that declares no
    convention: rounding it would mean picking a rule the profile does not have.
    """
    if value == value.to_integral_value():
        return value
    if rounding is None:
        return None
    return value.quantize(_ONE_PESO, rounding=_ROUNDING[rounding])


def amount_text(value: Decimal, profile: DiotLayoutProfile) -> str | None:
    """One amount as the layout writes it, or ``None`` when it is not representable.

    The profile's amount fields carry no sign and no decimal separator, so a negative, a
    non-finite value, or one that does not fit the field's 14 digits has no text at all.
    """
    if not value.is_finite() or value < 0:
        return None
    integral = rounded_pesos(value, profile.amount_rounding)
    if integral is None:
        return None
    digits = str(int(integral))
    return digits if len(digits) <= MAX_AMOUNT_DIGITS else None


def _row_refusals(row: DiotRow, profile: DiotLayoutProfile) -> tuple[Finding, ...]:
    """One vendor's row checked field by field, in layout order."""
    subject = _subject(row)
    findings: list[Finding] = []
    known = {field.name for field in profile.fields}
    findings.extend(
        Finding(
            code=DiotRefusalCode.VALUE_UNREPRESENTABLE.value,
            subject=subject,
            detail=f"{name} is not a field of profile {profile.version}",
        )
        for name in sorted(set(row.amounts) - known)
    )
    findings.extend(_identification_refusals(row, profile, subject))
    findings.extend(_amount_refusals(row, profile, subject))
    findings.extend(_coherence_refusals(row, subject))
    return tuple(findings)


def _subject(row: DiotRow) -> str:
    """What identifies a refused row: its RFC, else the foreign id, else its type."""
    return row.vendor_rfc.strip() or row.num_id_fiscal.strip() or row.tipo_tercero


def _refused(code: DiotRefusalCode, subject: str, detail: str) -> Finding:
    """One refusal, in the only shape this module raises."""
    return Finding(code=code.value, subject=subject, detail=detail)


def _identification_refusals(
    row: DiotRow, profile: DiotLayoutProfile, subject: str
) -> tuple[Finding, ...]:
    """Fields 1–7 and the manifiesto, checked against the catalogs and the conditional rules."""
    values = identification_values(row, profile)
    findings: list[Finding] = []
    tipo = values["tipo_tercero"]
    if tipo not in THIRD_PARTY_TYPES:
        findings.append(
            _refused(
                DiotRefusalCode.INVALID_THIRD_PARTY_TYPE,
                subject,
                f"{tipo!r} is not one of {THIRD_PARTY_TYPES} (§3.1)",
            )
        )
        tipo = ""
    operation = values["tipo_operacion"]
    if not operation:
        findings.append(
            _refused(
                DiotRefusalCode.OPERATION_UNRESOLVED,
                subject,
                "neither the row nor the profile declares which 'tipo de operación' this third"
                " party carries, and guessing one would be inventing a catalog entry",
            )
        )
    elif tipo and operation not in OPERATIONS_BY_THIRD_PARTY[tipo]:
        findings.append(
            _refused(
                DiotRefusalCode.OPERATION_NOT_ALLOWED,
                subject,
                f"operation {operation!r} is not allowed for third party {tipo}"
                f" ({sorted(OPERATIONS_BY_THIRD_PARTY[tipo])}, §3.1)",
            )
        )
    findings.extend(_rfc_refusals(values, tipo, subject))
    findings.extend(_foreign_refusals(values, tipo, subject))
    if values["manifiesto"] not in MANIFIESTOS:
        findings.append(
            _refused(
                DiotRefusalCode.INVALID_MANIFESTO,
                subject,
                f"manifiesto {values['manifiesto']!r} is not one of {MANIFIESTOS} (§3.5)",
            )
        )
    findings.extend(_width_refusals(values, profile, subject))
    return tuple(findings)


def _rfc_refusals(values: dict[str, str], tipo: str, subject: str) -> tuple[Finding, ...]:
    """Field 3: obligatory for a national or global third party, empty for a foreign one."""
    rfc = values["rfc"].strip()
    if tipo == THIRD_PARTY_EXTRANJERO:
        if not rfc:
            return ()
        return (
            _refused(
                DiotRefusalCode.VALUE_NOT_ALLOWED,
                subject,
                "the RFC must be empty for a foreign third party (§3.1)",
            ),
        )
    if not rfc:
        return (
            _refused(
                DiotRefusalCode.INVALID_RFC,
                subject,
                "the RFC is obligatory for a national or global third party (§3.1)",
            ),
        )
    try:
        normalized = Rfc(rfc).value
    except ValueError:
        return (
            _refused(
                DiotRefusalCode.INVALID_RFC,
                subject,
                f"{rfc!r} is not a Registro Federal de Contribuyentes clave (§3.1)",
            ),
        )
    if tipo == THIRD_PARTY_GLOBAL and normalized != GLOBAL_RFC:
        return (
            _refused(
                DiotRefusalCode.INVALID_RFC,
                subject,
                f"a global third party carries {GLOBAL_RFC}, not {normalized!r} (§3.1)",
            ),
        )
    return ()


def _foreign_refusals(values: dict[str, str], tipo: str, subject: str) -> tuple[Finding, ...]:
    """Fields 4–7: obligatory for a foreign third party, and empty for every other type."""
    if tipo != THIRD_PARTY_EXTRANJERO:
        return tuple(
            _refused(
                DiotRefusalCode.VALUE_NOT_ALLOWED,
                subject,
                f"{name} must be empty for third party {tipo or '(unknown)'} (§3.1)",
            )
            for name in ("num_id_fiscal", "nombre_extranjero", "pais", "lugar_jurisdiccion")
            if values[name].strip()
        )
    findings: list[Finding] = []
    if not values["num_id_fiscal"].strip():
        findings.append(
            _refused(
                DiotRefusalCode.MISSING_FOREIGN_IDENTIFICATION,
                subject,
                "a foreign third party must state its 'Número de identificación fiscal' (§3.1)",
            )
        )
    if not values["nombre_extranjero"].strip():
        findings.append(
            _refused(
                DiotRefusalCode.MISSING_FOREIGN_NAME,
                subject,
                "a foreign third party must state its 'Nombre del extranjero' (§3.1)",
            )
        )
    pais = values["pais"].strip()
    if not pais:
        findings.append(
            _refused(
                DiotRefusalCode.MISSING_COUNTRY,
                subject,
                "a foreign third party must state its país de residencia fiscal (§3.1)",
            )
        )
    elif pais not in COUNTRIES:
        findings.append(
            _refused(
                DiotRefusalCode.INVALID_COUNTRY,
                subject,
                f"{pais!r} is not in the instructivo's catálogo de países (§5)",
            )
        )
    elif pais == COUNTRY_OTHER and not values["lugar_jurisdiccion"].strip():
        findings.append(
            _refused(
                DiotRefusalCode.MISSING_JURISDICTION,
                subject,
                f"país {COUNTRY_OTHER!r} requires 'Especificar lugar de jurisdicción fiscal'"
                " (§3.1)",
            )
        )
    elif pais != COUNTRY_OTHER and values["lugar_jurisdiccion"].strip():
        findings.append(
            _refused(
                DiotRefusalCode.VALUE_NOT_ALLOWED,
                subject,
                f"'lugar_jurisdiccion' must be empty unless the país is {COUNTRY_OTHER} (§3.1)",
            )
        )
    return tuple(findings)


def _width_refusals(
    values: dict[str, str], profile: DiotLayoutProfile, subject: str
) -> tuple[Finding, ...]:
    """Every non-amount field, checked against the width the instructivo states."""
    return tuple(
        _refused(
            DiotRefusalCode.VALUE_UNREPRESENTABLE,
            subject,
            f"{field.name} is {len(values[field.name])} characters and the layout allows"
            f" {field.max_length}",
        )
        for field in profile.fields
        if field.kind is not FieldKind.AMOUNT and len(values[field.name]) > field.max_length
    )


def _amount_refusals(row: DiotRow, profile: DiotLayoutProfile, subject: str) -> tuple[Finding, ...]:
    """Fields 8–53: finite, non-negative, whole-peso under the declared rule, ≤ 14 digits."""
    findings: list[Finding] = []
    for field in profile.fields:
        if field.kind is not FieldKind.AMOUNT:
            continue
        value = row.amount(field.name)
        if not value.is_finite():
            findings.append(
                _refused(
                    DiotRefusalCode.NON_FINITE_AMOUNT,
                    subject,
                    f"{field.name} is {value}: a DIOT amount field carries no non-finite value",
                )
            )
            continue
        if amount_text(value, profile) is None:
            findings.append(_amount_refusal(field.name, value, profile, subject))
    return tuple(findings)


def _amount_refusal(
    field_name: str, value: Decimal, profile: DiotLayoutProfile, subject: str
) -> Finding:
    """Why one amount cannot be written: negative, too wide, or needing an unstated rounding."""
    if value < 0:
        return _refused(
            DiotRefusalCode.VALUE_UNREPRESENTABLE,
            subject,
            f"{field_name} is {value}: the layout's amount fields carry no sign",
        )
    if value != value.to_integral_value() and profile.amount_rounding is None:
        return _refused(
            DiotRefusalCode.ROUNDING_UNCONFIRMED,
            subject,
            f"{field_name} is {value} and profile {profile.version} declares no peso-rounding"
            " rule, so rounding it would be inventing one",
        )
    return _refused(
        DiotRefusalCode.VALUE_UNREPRESENTABLE,
        subject,
        f"{field_name} is {value}, which does not fit {MAX_AMOUNT_DIGITS} digits",
    )


def _coherence_refusals(row: DiotRow, subject: str) -> tuple[Finding, ...]:
    """The two arithmetic relations the instructivo states between amount fields.

    Both are checks on what the row *claims*, not adjustments of it: a month whose
    ``devoluciones`` exceed its ``valor total`` is refused rather than netted, and an acreditable
    figure with no ``valor total`` behind it is refused rather than dropped.
    """
    findings: list[Finding] = []
    for devoluciones, total in _DEVOLUCIONES_OF.items():
        claimed = row.amount(devoluciones)
        valor = row.amount(total)
        if _arithmetic(claimed, valor) and claimed > valor:
            findings.append(
                _refused(
                    DiotRefusalCode.DEVOLUCIONES_EXCEED_TOTAL,
                    subject,
                    f"{devoluciones} is {claimed} and must be ≤ {total} ({valor}) (§3.2)",
                )
            )
    for acreditable, total in _ACREDITABLE_OF.items():
        claimed = row.amount(acreditable)
        valor = row.amount(total)
        if _arithmetic(claimed, valor) and claimed != 0 and valor == 0:
            findings.append(
                _refused(
                    DiotRefusalCode.ACREDITABLE_WITHOUT_TOTAL,
                    subject,
                    f"{acreditable} is {claimed} but {total} is 0, and §3.3 enters an"
                    " acreditable figure only where its valor total is greater than zero",
                )
            )
    return tuple(findings)


def _arithmetic(claimed: Decimal, valor: Decimal) -> bool:
    """Are both amounts usable for an arithmetic relation?

    A negative or non-finite amount has already been refused as unrepresentable; comparing it
    here would report a second, derived complaint about the same value.
    """
    return claimed.is_finite() and valor.is_finite() and claimed >= 0 and valor >= 0
