"""`OpenpyxlWorkbookWriter` — §11 M4's workbook, encoded as a real `.xlsx`.

The only module in the project that imports `openpyxl` (§4 rule 5 keeps the library in
`infrastructure`, and §4 rule 7 keeps `contabilidad` from ever importing it). Its whole job is
translation: a `Sheet` becomes a worksheet, a `Decimal` cell becomes a numeric cell with an
exact value, and the totals the projection computed are written below the rows so a reader can
see the report add up.

Why amounts are written as `Decimal`: `openpyxl` accepts `Decimal` in its numeric types and
serialises the exact value, so no figure passes through a float on the way to a cell (§12).
"""

from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook  # type: ignore[import-untyped]
from openpyxl.styles import Font  # type: ignore[import-untyped]
from openpyxl.worksheet.worksheet import Worksheet  # type: ignore[import-untyped]

from sat_descarga_masiva.export.workbook import AccountingWorkbook, Sheet

__all__ = ["OpenpyxlWorkbookWriter"]

#: Money's display format. The *value* stays the exact `Decimal`; only its presentation is
#: two decimals, which is what a contador reads.
_MONEY_FORMAT = "#,##0.00"


def _write_sheet(worksheet: Worksheet, sheet: Sheet) -> None:
    """One sheet: a bold header, the rows, then the totals below a blank line."""
    worksheet.append(list(sheet.headers))
    for cell in worksheet[1]:
        cell.font = Font(bold=True)
    for row in sheet.rows:
        worksheet.append(list(row.values))
    _money_format(worksheet, sheet)
    if sheet.totals:
        worksheet.append([])
        for label, amount in sheet.totals:
            worksheet.append([label, amount])
            worksheet.cell(row=worksheet.max_row, column=2).number_format = _MONEY_FORMAT
    worksheet.freeze_panes = "A2"


def _money_format(worksheet: Worksheet, sheet: Sheet) -> None:
    """Format every numeric column that carries an amount, found by its header."""
    money_columns = {
        index for index, header in enumerate(sheet.headers, start=1) if header in _MONEY_HEADERS
    }
    if not money_columns:
        return
    for row in worksheet.iter_rows(min_row=2, max_row=len(sheet.rows) + 1):
        for cell in row:
            if cell.column in money_columns and cell.value is not None:
                cell.number_format = _MONEY_FORMAT


#: The headers whose cells are amounts, so a reader sees pesos formatted as pesos.
_MONEY_HEADERS = frozenset(
    {"cargo", "abono", "saldo", "neto", "valor", "base", "iva_acreditable", "iva_retenido"}
)


class OpenpyxlWorkbookWriter:
    """Implements `application.ports.report_writer.WorkbookWriter` with `openpyxl`."""

    def write(self, workbook: AccountingWorkbook) -> bytes:
        """Encode the nine sheets; the bytes are the file a user opens."""
        book = Workbook()
        book.remove(book.active)
        for sheet in workbook.sheets:
            _write_sheet(book.create_sheet(sheet.name), sheet)
        book.properties.title = f"{workbook.client_rfc} {workbook.period}"
        book.properties.creator = "sat-descarga-masiva"
        buffer = BytesIO()
        book.save(buffer)
        return buffer.getvalue()
