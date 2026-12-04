"""The accounting workbook as data — before any file format exists (§11 M4).

§11 M4 fixes the workbook's *shape*: exactly nine sheets, in that order. That invariant is a
property of the report, not of the encoder, so it is enforced here: `AccountingWorkbook`
refuses a sheet list that is not the nine, and `Sheet` refuses a row whose width disagrees
with its header or a total that is not a `Decimal`.

Money never becomes a float on the way out (§12). A `Cell` is therefore text, a `Decimal` or
`None` — never a `float`, and `Row` refuses one outright, because a float that reached a
spreadsheet would be a figure nobody can re-derive.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

__all__ = [
    "AccountingWorkbook",
    "Cell",
    "OrderedRows",
    "Row",
    "SHEETS",
    "Sheet",
    "workbook_file_name",
]

#: §11 M4's nine sheets, in the order the milestone names them.
SHEETS: Final[tuple[str, ...]] = (
    "CFDIs_Raw",
    "Asientos",
    "Auxiliar_Clientes",
    "Auxiliar_Proveedores",
    "Resumen_IVA",
    "Catalogo_Sin_Asiento",
    "Requiere_Revision",
    "Reconciliacion",
    "Politicas_Aplicadas",
)

#: One cell: text, an exact amount, a count, or nothing at all. A count is an `int` because
#: it is a number of rows, not money — every *amount* stays a `Decimal` (§12).
Cell = str | int | Decimal | None

#: A sheet's rows, kept as a tuple so a projection cannot append to a finished workbook.
OrderedRows = tuple["Row", ...]


def _reject_float(value: object, where: str) -> None:
    """§12/§4: money is `Decimal`, so a float is refused where it would be written."""
    if isinstance(value, float):
        raise ValueError(
            f"{where}: {value!r} is a float — §12 forbids float in a report's money; the"
            " projection must pass a Decimal"
        )


@dataclass(frozen=True)
class Row:
    """One row of a sheet: cells only, in the sheet's column order."""

    values: tuple[Cell, ...]

    def __post_init__(self) -> None:
        for value in self.values:
            _reject_float(value, "row")


@dataclass(frozen=True)
class Sheet:
    """One worksheet: its name, its header, its rows and its totals.

    ``totals`` is a tuple of ``(label, amount)`` pairs written below the rows. It is separate
    from the rows because a total is a *check*, not data: a reader must be able to see that
    the report added up what it printed.

    """

    name: str
    headers: tuple[str, ...]
    rows: OrderedRows = ()
    totals: tuple[tuple[str, Decimal], ...] = ()

    def __post_init__(self) -> None:
        if self.name not in SHEETS:
            raise ValueError(f"{self.name!r} is not one of §11 M4's nine sheets: {SHEETS}")
        if not self.headers:
            raise ValueError(f"{self.name}: a sheet with no header has no columns to read")
        for row in self.rows:
            if len(row.values) != len(self.headers):
                raise ValueError(
                    f"{self.name}: a row has one cell per column, got {len(row.values)} for"
                    f" {len(self.headers)}"
                )
        for label, amount in self.totals:
            _reject_float(amount, f"{self.name}.{label}")


@dataclass(frozen=True)
class AccountingWorkbook:
    """One client's period report: exactly §11 M4's nine sheets, in order."""

    client_rfc: str
    period: str
    sheets: tuple[Sheet, ...]

    def __post_init__(self) -> None:
        names = tuple(sheet.name for sheet in self.sheets)
        if names != SHEETS:
            raise ValueError(
                "§11 M4 fixes the workbook at nine sheets in order; got"
                f" {names} instead of {SHEETS}"
            )

    def sheet(self, name: str) -> Sheet:
        """The named sheet; a name outside the nine is a caller error, never a blank sheet."""
        for sheet in self.sheets:
            if sheet.name == name:
                return sheet
        raise ValueError(f"{name!r} is not one of §11 M4's nine sheets")

    @property
    def file_name(self) -> str:
        """§11 M4's output convention: ``<Cliente>_<AAAAMM>.xlsx``."""
        return workbook_file_name(self.client_rfc, self.period)


def workbook_file_name(client_rfc: str, period: str) -> str:
    """The name M4 fixes for one taxpayer-month: ``<Cliente>_<AAAAMM>.xlsx``.

    The convention lives in exactly one place because a second reader needs it: the
    History screen derives which file a run *should* have produced from that run's own
    taxpayer and period, so it can report a report the file no longer backs as missing
    instead of claiming it exists. Deterministic by contract (§11 M4), so a later run of
    the same month overwrites the same file — which is why ownership is never inferred
    from the name alone.
    """
    return f"{client_rfc}_{period.replace('-', '')}.xlsx"
