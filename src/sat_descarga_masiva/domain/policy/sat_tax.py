"""The SAT technical rule's own arithmetic: source validation, never accounting rounding.

`Base`, `TasaOCuota` and `Importe` do not relate by ordinary rounding. The CFDI 4.0 technical
validation admits an *interval*, because the written `Base` may itself be a rounded statement:
the window opens by half an ulp of the written base on each side, then closes onto the code
count the source wrote for `Importe` — truncated below, rounded up above. `16.00` on
`Base="100.00"` at 16 % is therefore valid because it sits inside `15.99 .. 16.01`, and an
equality check would reject documents SAT accepts.

Nothing here rounds money. A `NormalizedAmount` stays the only thing an entry books, and
`MoneyPolicy` is deliberately absent: using its half-up equality as the validity rule would
answer the wrong question — what the amount should be recomputed as, instead of which
amounts the source's own three numbers permit.

Both written scales participate: `NumDecimalesBase` widens the raw bounds and
`NumDecimalesImporte` closes them, so `Base="100.00"` and `Base="100.0000"` — the same amount
at two precisions — admit different windows. That is why the source text, not the normalized
decimal, is the input here.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

#: The formula's own slack on the upper raw bound, so a value sitting exactly on the half-ulp
#: edge is not pushed out of the window by its own subtraction. Written as a `Decimal` so no
#: binary float ever enters the arithmetic.
_UPPER_EPSILON = Decimal("1e-12")


def source_decimals(text: str) -> int:
    """How many decimals the source wrote — `"50"` → 0, `"50.0000"` → 4.

    Trailing zeros are counted, not stripped: `"100.00"` claims two decimals and `"100.0000"`
    claims four, and the SAT window is wider for the coarser claim. The text is read as
    written; malformed numeric text is the parse boundary's business, not this function's.
    """
    _, _, fraction = text.partition(".")
    return len(fraction)


def sat_importe_interval(
    *,
    base: Decimal,
    tasa_o_cuota: Decimal,
    base_decimals: int,
    importe_decimals: int,
) -> tuple[Decimal, Decimal]:
    """The inclusive `Importe` window the source's own `Base` and rate permit.

    ``lower`` truncates the raw lower bound at the written `Importe` scale and ``upper``
    rounds the raw upper bound up at the same scale — the two operations the rule names,
    applied after the caller has established the operands are non-negative.
    """
    half_ulp = Decimal(1).scaleb(-base_decimals) / 2
    step = Decimal(1).scaleb(-importe_decimals)
    lower_raw = (base - half_ulp) * tasa_o_cuota
    upper_raw = (base + half_ulp - _UPPER_EPSILON) * tasa_o_cuota
    return (
        lower_raw.quantize(step, rounding=ROUND_DOWN),
        upper_raw.quantize(step, rounding=ROUND_CEILING),
    )


def importe_in_interval(
    importe: Decimal,
    *,
    base: Decimal,
    tasa_o_cuota: Decimal,
    base_decimals: int,
    importe_decimals: int,
) -> bool:
    """Whether the stated `Importe` sits inside the window, both bounds included."""
    lower, upper = sat_importe_interval(
        base=base,
        tasa_o_cuota=tasa_o_cuota,
        base_decimals=base_decimals,
        importe_decimals=importe_decimals,
    )
    return lower <= importe <= upper
