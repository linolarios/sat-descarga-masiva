"""The DIOT file: a draft becomes pipe-delimited bytes, or it becomes a refusal (§9).

§9's gate is the whole point of the split: the *gate* lives in `diot.representability` and the
*serializer* lives here, so the file's conventions — encoding, delimiter, terminator, the
absence of a trailing pipe — can be adjusted in one module without touching a projection, a
domain model or a validation rule.

The order is fixed: check, then encode. §9 says *the tool never writes a file containing a value
the active profile cannot represent*, so :func:`serialize` refuses (raises) rather than emitting a
best-effort line, and it never repairs a value the gate would have refused.

Serialization decisions, documented as decisions because the 2025 instructive states only some of
them (the profile says which is which):

- **UTF-8, no BOM.** The instructivo does require UTF-8 (section 2); it says nothing about a BOM,
  and none is written.
- **``|`` between fields, no trailing pipe.** §3.6's example row is 54 fields with 53 pipes and
  nothing after the manifiesto.
- **``LF`` between rows.** Neither the document nor its image example states a terminator, so the
  convention is the profile's ``line_terminator``.
- **whole pesos as plain digits**, no decimal separator, no thousands separator (§3.2–3.5), with
  the profile's declared rounding rule applied to a fractional value.
"""

from __future__ import annotations

from sat_descarga_masiva.diot.layout import DiotLayoutProfile, FieldKind
from sat_descarga_masiva.diot.projection import DiotProjection, DiotRow
from sat_descarga_masiva.diot.representability import (
    DiotRefusalCode,
    amount_text,
    identification_values,
    refusals,
)

__all__ = ["DiotRefusalCode", "refusals", "render", "row_values", "serialize"]


def row_values(row: DiotRow, profile: DiotLayoutProfile) -> dict[str, str]:
    """The whole row, field by field, in the layout's own names.

    Only ever called after :func:`refusals` returned nothing: an amount that cannot be written
    has no text, and pretending otherwise is what the gate exists to prevent.
    """
    values = identification_values(row, profile)
    for field in profile.fields:
        if field.kind is not FieldKind.AMOUNT:
            continue
        amount = amount_text(row.amount(field.name), profile)
        values[field.name] = "" if amount is None else amount
    return values


def render(*, projection: DiotProjection, profile: DiotLayoutProfile) -> str:
    """The draft as the profile's text — or a raise, because a refusal is not a file.

    An empty projection is §9's "sin operaciones" and renders as the empty string: a month with
    nothing to declare is not an error, and no row is invented to say so. The use case does not
    store that empty string — a declaration "sin operaciones" belongs to the SAT platform, not
    to a zero-byte file.
    """
    blocking = refusals(projection=projection, profile=profile)
    if blocking:
        codes = sorted({finding.code for finding in blocking})
        raise ValueError(
            f"§9: the draft cannot be written under profile {profile.version}: {codes}"
        )
    return "".join(
        profile.delimiter.join(row_values(row, profile)[field.name] for field in profile.fields)
        + profile.line_terminator
        for row in projection.rows
    )


def serialize(*, projection: DiotProjection, profile: DiotLayoutProfile) -> bytes:
    """The draft as the file's own bytes: the profile's encoding, and nothing else added."""
    return render(projection=projection, profile=profile).encode(profile.encoding)
