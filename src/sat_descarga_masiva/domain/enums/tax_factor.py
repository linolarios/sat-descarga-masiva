"""`c_TipoFactor` — how a CFDI states that a tax applies (§8a/tax-word-not-bookable).

Domain-only vocabulary: the word is the *source* fact, never a satcfdi object and never an
accounting meaning. §8a/tax-word-not-bookable fixes the set to `Tasa`, `Cuota` and `Exento`, and
anything else is **not** a factor: :meth:`TipoFactor.of` answers ``None`` rather than raising or
guessing, because §8/skipped-vs-needs-review requires unsupported input to reach a review path
and never a silent posting.

Recognition is not permission to post. Whether the combination of `Impuesto`, factor and
`TasaOCuota` is fiscally applicable is the versioned `c_TasaOCuota` catalog's answer, which this
slice leaves unresolved: a recognised factor only says the fact is *shaped* like one.

"""

from __future__ import annotations

from enum import StrEnum


class TipoFactor(StrEnum):
    """The three catalog words a tax fact may be shaped as (§8a/tax-word-not-bookable)."""

    TASA = "Tasa"
    CUOTA = "Cuota"
    EXENTO = "Exento"

    @classmethod
    def of(cls, value: str) -> TipoFactor | None:
        """The typed factor, or ``None`` when the source word is not one.

        ``None`` is the entire vocabulary for "unsupported": the caller must send the fact down
        its review path (§8/skipped-vs-needs-review), so an unknown word can never be booked as
        though it were an ordinary taxable transfer. Nothing is normalized here — the word is
        compared as sourced, because case-folding or trimming would be a second, invented
        catalog.

        """
        try:
            return cls(value)
        except ValueError:
            return None
