"""`DiotLayoutProfile` — §9's versioned description of the DIOT bulk-load file.

§9 is explicit about the shape (``version, effective_from, effective_to, field_count, encoding,
delimiter, fields[], source_document``) and about the reason: the SAT changes the file and the
tool must be able to say *which* file it produced. So the layout is data here — field order,
type, width and obligation — and nothing about the file is hardcoded in the encoder.

Two flags keep the tool honest about what it knows:

- ``specification_verified`` says whether an *authoritative* SAT document established this
  profile. A profile that is not verified is still usable as a value, but the renderer refuses
  to emit a file for it (§9: the tool generates and pre-validates; it does not guess). Tests use
  an explicitly **test-only** profile, labelled in its ``source_document``, to exercise the
  encoder — never presenting it as SAT-compatible.
- ``amount_rounding`` is ``None`` unless the profile declares a convention. A value that would
  need rounding is then refused rather than silently rounded: a rounding rule nobody has stated
  is not one the tool may invent, because it would put a wrong figure in a filed report. Where a
  profile *does* declare one (the 2025 DIOT profile declares ``HALF_DOWN``), the encoder applies
  exactly that rule and the profile's ``source_document`` says where it came from.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

__all__ = [
    "AmountRounding",
    "DiotField",
    "DiotLayoutProfile",
    "FieldKind",
    "SUPPORTED_ENCODINGS",
]

#: The encodings a profile may declare. §9's research says the platform rejects ANSI, so UTF-8
#: is the only member a profile can name today — a new one is a new member, never a rename.
SUPPORTED_ENCODINGS: Final[tuple[str, ...]] = ("utf-8",)

#: A DIOT amount is a whole-peso figure no wider than 14 digits.
MAX_AMOUNT_DIGITS: Final[int] = 14


class FieldKind(StrEnum):
    """What a field may carry — the domain the representability gate checks (§9)."""

    AMOUNT = "amount"
    TEXT = "text"
    CODE = "code"


class AmountRounding(StrEnum):
    """The peso-rounding conventions a profile may declare, once one is authoritative.

    ``HALF_DOWN`` is the conventional whole-peso rule the DIOT is filed with: the fractional
    part ``.01``–``.50`` rounds down and ``.51``–``.99`` rounds up, i.e. nearest peso with an
    exact half-peso going *down* (``100.50`` → ``100``, ``101.50`` → ``101``). It is **not** the
    same as Python's ``round()``, whose tie behaviour is not this convention, so the profile
    names it and the encoder implements it with ``Decimal`` (see `diot.render`).

    ``HALF_UP`` and ``TRUNCATE`` are here because they are the two neighbouring conventions a
    later instructivo could name instead; neither is applied to a profile by default —
    ``DiotLayoutProfile.amount_rounding`` stays ``None`` until a profile declares a rule.
    """

    HALF_DOWN = "half_down"
    HALF_UP = "half_up"
    TRUNCATE = "truncate"


@dataclass(frozen=True)
class DiotField:
    """One field of the layout: where it sits, what it may hold, and when it is required.

    ``required`` is the *unconditional* obligation; ``conditional`` names the obligation the
    instructivo attaches to another field's value (e.g. "required when ``tipo_tercero`` is
    ``05``"), as data. The conditions are enforced by `diot.representability`, and stating them
    here keeps the profile readable against the document it was transcribed from.
    """

    ordinal: int
    name: str
    kind: FieldKind
    max_length: int
    required: bool = False
    conditional: str | None = None

    def __post_init__(self) -> None:
        if self.ordinal < 1:
            raise ValueError(f"{self.name}: an ordinal is a position, never {self.ordinal}")
        if not self.name.strip():
            raise ValueError("a field needs the name the projection fills it by")
        if self.max_length < 1:
            raise ValueError(f"{self.name}: a field with no width represents nothing")


@dataclass(frozen=True)
class DiotLayoutProfile:
    """One version of the DIOT file layout (§9), with the document that establishes it.

    ``fields`` is the whole layout in order, and ``field_count`` must agree with it: a profile
    that says 54 and lists 47 is exactly the failure mode §9's profile exists to prevent.
    """

    version: str
    effective_from: str
    effective_to: str | None
    field_count: int
    encoding: str
    delimiter: str
    fields: tuple[DiotField, ...]
    source_document: str
    specification_verified: bool = False
    line_terminator: str = "\n"
    amount_rounding: AmountRounding | None = None
    tipo_operacion_nacional: str | None = None

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("§9: a layout profile is versioned, so an empty version is not one")
        if not self.source_document.strip():
            raise ValueError(
                f"profile {self.version}: §9 requires a source_document — a layout nobody can"
                " trace is a layout nobody can trust"
            )
        if self.encoding not in SUPPORTED_ENCODINGS:
            raise ValueError(
                f"profile {self.version}: {self.encoding!r} is not a declared encoding"
                f" {SUPPORTED_ENCODINGS}"
            )
        if len(self.delimiter) != 1:
            raise ValueError(
                f"profile {self.version}: a delimiter is one character, got {self.delimiter!r}"
            )
        if len(self.fields) != self.field_count:
            raise ValueError(
                f"profile {self.version}: field_count {self.field_count} does not match the"
                f" {len(self.fields)} fields it lists"
            )
        ordinals = tuple(field.ordinal for field in self.fields)
        if ordinals != tuple(range(1, self.field_count + 1)):
            raise ValueError(
                f"profile {self.version}: fields must be listed in ordinal order 1.."
                f"{self.field_count}, got {ordinals}"
            )
        names = tuple(field.name for field in self.fields)
        if len(set(names)) != len(names):
            raise ValueError(f"profile {self.version}: two fields share a name: {names}")

    def covers(self, period: str) -> bool:
        """Is this profile in effect for ``period`` (§9's effective window)?"""
        if period < self.effective_from:
            return False
        return self.effective_to is None or period <= self.effective_to

    def field(self, name: str) -> DiotField:
        """The named field; a name the layout does not have is a caller error, not a blank."""
        for field in self.fields:
            if field.name == name:
                return field
        raise ValueError(f"profile {self.version}: no field {name!r}")

    @property
    def is_authoritative(self) -> bool:
        """Can this profile's layout be trusted to produce a file the SAT accepts?

        ``False`` is the honest answer for a layout assembled from secondary renderings, and it
        is what stops the renderer from emitting (§9).
        """
        return self.specification_verified
