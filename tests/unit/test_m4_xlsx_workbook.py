"""M4: the actual `.xlsx` a person opens, and the sink that stores it (§11 M4).

The projection is proven elsewhere; this tier crosses the last two seams with real code —
`openpyxl` writes the bytes, `openpyxl` reads them back, and the file lands under §11 M4's
name in a directory the caller chose. A workbook that only existed as a dataclass would be the
"projection without a workbook" this milestone is not allowed to ship.
"""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook  # type: ignore[import-untyped]

from sat_descarga_masiva.application.ports.accounting import AccountMapping
from sat_descarga_masiva.application.use_cases.export_period import ExecuteExportUseCase
from sat_descarga_masiva.export.projection import HEADERS
from sat_descarga_masiva.export.workbook import SHEETS, AccountingWorkbook, Row, Sheet
from sat_descarga_masiva.infrastructure.export.xlsx_workbook import OpenpyxlWorkbookWriter
from sat_descarga_masiva.infrastructure.output.filesystem_output import FilesystemOutputSink
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryDocumentRepository,
    InMemoryJournalEntryStore,
    InMemoryLedgerQuery,
)


class _Provider:
    """A one-chart `MappingProvider`, which is all the export use case asks for."""

    def __init__(self, mapping: AccountMapping) -> None:
        self._mapping = mapping

    def mapping_for(self, client_rfc: object) -> AccountMapping:
        return self._mapping


def _workbook() -> AccountingWorkbook:
    """Nine sheets, one of them carrying a row, a total and money."""
    sheets: list[Sheet] = []
    for name in SHEETS:
        if name == "Asientos":
            sheets.append(
                Sheet(
                    name=name,
                    headers=HEADERS[name],
                    rows=(
                        Row(
                            (
                                "2024-05-15",
                                "key",
                                "4.3",
                                "posted",
                                "333E4567-E89B-12D3-A456-000000000001",
                                "601-001",
                                "gasto",
                                Decimal("100.05"),
                                None,
                                "",
                            )
                        ),
                    ),
                    totals=(("debe_posted", Decimal("100.05")),),
                )
            )
        else:
            sheets.append(Sheet(name=name, headers=HEADERS[name]))
    return AccountingWorkbook(client_rfc="AAA010101AAA", period="2024-05", sheets=tuple(sheets))


def test_the_bytes_are_a_workbook_with_the_nine_sheets_in_order() -> None:
    content = OpenpyxlWorkbookWriter().write(_workbook())

    assert content[:2] == b"PK"  # a zip container: the file openpyxl produced
    book = load_workbook(BytesIO(content))
    assert book.sheetnames == list(SHEETS)
    assert book.properties.title == "AAA010101AAA 2024-05"


def test_the_sheet_carries_its_header_its_row_and_its_total() -> None:
    book = load_workbook(BytesIO(OpenpyxlWorkbookWriter().write(_workbook())))
    sheet = book["Asientos"]

    assert [cell.value for cell in sheet[1]] == list(HEADERS["Asientos"])
    assert sheet.cell(row=1, column=1).font.bold is True
    assert sheet.cell(row=2, column=1).value == "2024-05-15"
    # §12: the amount is exact — 100.05 did not become 100.04999999999998 on the way
    assert Decimal(str(sheet.cell(row=2, column=8).value)) == Decimal("100.05")
    assert sheet.cell(row=2, column=8).number_format == "#,##0.00"
    # the total sits below the rows, labelled, so a reader can see the report add up
    assert sheet.cell(row=4, column=1).value == "debe_posted"
    assert Decimal(str(sheet.cell(row=4, column=2).value)) == Decimal("100.05")


def test_a_sheet_with_no_rows_still_exists_with_its_header() -> None:
    book = load_workbook(BytesIO(OpenpyxlWorkbookWriter().write(_workbook())))

    assert [cell.value for cell in book["Resumen_IVA"][1]] == list(HEADERS["Resumen_IVA"])
    assert book["Resumen_IVA"].max_row == 1


def test_the_sink_writes_the_named_file_atomically(tmp_path: Path) -> None:
    sink = FilesystemOutputSink(tmp_path)

    assert sink.store("AAA010101AAA_202405.xlsx", b"bytes") == "AAA010101AAA_202405.xlsx"
    assert (tmp_path / "AAA010101AAA_202405.xlsx").read_bytes() == b"bytes"
    assert [path.name for path in tmp_path.iterdir()] == ["AAA010101AAA_202405.xlsx"]


@pytest.mark.parametrize("name", ["../escape.xlsx", "/absolute.xlsx", "dir/file.xlsx", ""])
def test_the_sink_refuses_a_name_that_is_not_a_bare_file(name: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        FilesystemOutputSink(tmp_path).store(name, b"bytes")
    assert list(tmp_path.iterdir()) == []


def test_the_use_case_writes_eleven_m4_s_name(tmp_path: Path) -> None:
    """The whole M4 path: read the ledger, project, encode, store — nothing mocked."""
    result = _export(tmp_path)

    assert result.written_as == "AAA010101AAA_202405.xlsx"
    assert (tmp_path / result.written_as).is_file()
    book = load_workbook(tmp_path / result.written_as)
    assert book.sheetnames == list(SHEETS)
    assert book["Reconciliacion"].cell(row=1, column=1).value == "comprobacion"


def test_a_use_case_without_a_sink_still_projects(tmp_path: Path) -> None:
    result = _export(tmp_path, sink=None)

    assert result.written is False
    assert result.written_as is None
    assert result.report.workbook.file_name == "AAA010101AAA_202405.xlsx"
    assert list(tmp_path.iterdir()) == []


def _export(tmp_path: Path, *, sink: bool | None = True) -> object:
    """The M4 use case over the in-memory ledger, with only the clock left out."""
    journal = InMemoryJournalEntryStore()
    documents = InMemoryDocumentRepository()
    use_case = ExecuteExportUseCase(
        ledger=InMemoryLedgerQuery(journal, documents),
        mapping=_Provider(AccountMapping(mapping_version="2026.01", accounts={})),
        writer=OpenpyxlWorkbookWriter(),
        sink=None if sink is None else FilesystemOutputSink(tmp_path),
    )
    return use_case.execute(client_rfc=_client(), period="2024-05")


def _client() -> object:
    from sat_descarga_masiva.domain.model.value_objects import Rfc

    return Rfc("AAA010101AAA")
