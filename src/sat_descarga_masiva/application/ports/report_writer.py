"""Encoding a workbook as bytes — the one seam between the projection and a file format.

§4 rule 7 makes ``export``/``diot`` consumers of ledger *projections*, and §4 rule 5 keeps
`openpyxl` an infrastructure concern. Both hold only if the workbook is a value the projection
produces and the file format is an adapter below it: this port is that boundary, so the pure
layer has no workbook library in its import graph at all.
"""

from __future__ import annotations

from typing import Protocol

from sat_descarga_masiva.export.workbook import AccountingWorkbook

__all__ = ["WorkbookWriter"]


class WorkbookWriter(Protocol):
    """One workbook, encoded — the bytes a sink stores."""

    def write(self, workbook: AccountingWorkbook) -> bytes: ...
