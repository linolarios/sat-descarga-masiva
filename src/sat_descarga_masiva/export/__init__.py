"""`export` — the Excel accounting report as data (§11 M4).

Pure: a `LedgerQuery` read in, an `AccountingWorkbook` out. No `openpyxl` (§4 rule 5 keeps it
in `infrastructure`), no persistence, no accounting judgment — the workbook reports what §8
already decided, and only `POSTED` entries feed the sub-ledgers and the IVA summary
(§8/ledger-fact-invariant).
"""
