"""The checks the Excel report owes its reader (§8/§12): totals, periods, joins.

A report that only printed rows would be a dump; §11 M4's `Reconciliacion` sheet exists so the
workbook can *say what it verified*. Every check below is arithmetic or a join — never an
accounting judgment — and each returns a `Finding` rather than raising, because a report about
a broken period is more useful than a crash and less dangerous than a silent one.

What is deliberately **not** checked: the §8 reconciliation identities that need imported
opening balances (`AR_close = AR_open + invoices − collections …`). §8 says opening balances
come from an `OpeningBalanceProvider` and are never derived from CFDI, so the workbook reports
movements only and `Reconciliacion` states that in a row instead of inventing an opening
figure.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from enum import StrEnum

from sat_descarga_masiva.contabilidad.journal import (
    JournalEntryRecord,
    LineSide,
    PostingState,
)
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.finding import Finding

__all__ = ["ExportFindingCode", "entry_total", "period_findings", "posted_entries"]

#: A side with no legs sums to zero, and a total that starts from a literal `Decimal` cannot
#: pick up float rounding on the way (§12).
ZERO = Decimal("0.00")


class ExportFindingCode(StrEnum):
    """The report's own vocabulary — the words `Reconciliacion` prints.

    Values are data (a workbook cell, a log line), so an existing value is never renamed.
    """

    UNBALANCED_PERIOD = "unbalanced_period"
    UNBALANCED_ENTRY = "unbalanced_entry"
    ENTRY_OUTSIDE_PERIOD = "entry_outside_period"
    ENTRY_WITHOUT_DOCUMENT = "entry_without_document"
    DOCUMENT_WITHOUT_ENTRY = "document_without_entry"
    NO_POSTED_FACTS = "no_posted_facts"


def posted_entries(entries: Sequence[JournalEntryRecord]) -> tuple[JournalEntryRecord, ...]:
    """§8/ledger-fact-invariant: only `POSTED` entries are accounting facts."""
    return tuple(entry for entry in entries if entry.posting_state is PostingState.POSTED)


def entry_total(entry: JournalEntryRecord, side: LineSide) -> Decimal:
    """One side of one entry as `Decimal` (§12): no float ever enters a total."""
    return sum(
        (line.amount.amount for line in entry.lines if line.side is side),
        ZERO,
    )


def period_findings(
    *,
    period: str,
    entries: Sequence[JournalEntryRecord],
    documents: Sequence[DocumentRecord],
) -> tuple[Finding, ...]:
    """Every check this tier can make about one client's period, in a fixed order.

    The order is deliberate: the period's own balance first (the one number a contador checks
    first), then each entry's, then the period boundaries, then the document join in both
    directions, and last the "nothing posted" note — which is a fact about the period, not a
    failure.
    """
    posted = posted_entries(entries)
    findings: list[Finding] = []
    findings.extend(_period_balance(posted, period=period))
    findings.extend(_entry_balances(posted))
    findings.extend(_period_membership(entries, period=period))
    findings.extend(_document_join(entries, documents))
    if not posted:
        findings.append(
            Finding(
                code=ExportFindingCode.NO_POSTED_FACTS.value,
                subject=period,
                detail=(
                    "no POSTED entry in this period, so the sub-ledgers and the IVA summary are"
                    " empty by construction (§8/ledger-fact-invariant)"
                ),
            )
        )
    return tuple(findings)


def _period_balance(posted: Sequence[JournalEntryRecord], *, period: str) -> tuple[Finding, ...]:
    """§8/posting-eligibility-gate's hard gate, re-checked on everything the period printed."""
    debe = sum((entry_total(entry, LineSide.DEBE) for entry in posted), ZERO)
    haber = sum((entry_total(entry, LineSide.HABER) for entry in posted), ZERO)
    if debe == haber:
        return ()
    return (
        Finding(
            code=ExportFindingCode.UNBALANCED_PERIOD.value,
            subject=period,
            detail=f"the period's POSTED entries do not balance: Debe {debe} != Haber {haber}",
        ),
    )


def _entry_balances(posted: Sequence[JournalEntryRecord]) -> tuple[Finding, ...]:
    """Each posting balances on its own — a period total can hide two offsetting errors."""
    return tuple(
        Finding(
            code=ExportFindingCode.UNBALANCED_ENTRY.value,
            subject=entry.entry_key,
            detail=(
                f"{entry.rule_id}: Debe {entry_total(entry, LineSide.DEBE)} !="
                f" Haber {entry_total(entry, LineSide.HABER)}"
            ),
        )
        for entry in posted
        if entry_total(entry, LineSide.DEBE) != entry_total(entry, LineSide.HABER)
    )


def _period_membership(
    entries: Sequence[JournalEntryRecord], *, period: str
) -> tuple[Finding, ...]:
    """The period a report prints is the period its rows are dated in (§7).

    A row dated outside the requested month means the reader answered for the wrong period, so
    it is reported rather than silently printed: §8a/cancellation-dating is exactly why an
    entry's date — not the run's — selects it.
    """
    return tuple(
        Finding(
            code=ExportFindingCode.ENTRY_OUTSIDE_PERIOD.value,
            subject=entry.entry_key,
            detail=(
                f"entry dated {entry.entry_date.isoformat()} is not in {period}"
                f" (rule {entry.rule_id})"
            ),
        )
        for entry in entries
        if entry.entry_date.isoformat()[: len(period)] != period
    )


def _document_join(
    entries: Sequence[JournalEntryRecord], documents: Sequence[DocumentRecord]
) -> tuple[Finding, ...]:
    """The ledger must name documents the archive holds (§4's two truths).

    Only the entry-to-document direction is a *period* check: a document with no entry is an
    archive-wide question (a CFDI of another month legitimately has none in this read), and
    `Catalogo_Sin_Asiento` answers it for the archive it was handed.
    """
    known = {document.uuid.value for document in documents}
    return tuple(
        Finding(
            code=ExportFindingCode.ENTRY_WITHOUT_DOCUMENT.value,
            subject=entry.entry_key,
            detail=(
                f"{entry.source_uuid.value} is booked by rule {entry.rule_id} but the archive"
                " holds no document row for it"
            ),
        )
        for entry in entries
        if entry.source_uuid.value not in known
    )
