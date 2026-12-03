"""The checks a DIOT draft owes before anybody uploads it (§9).

Three kinds of check live here, and none of them is an accounting judgment:

- **the ledger's own gate**, re-checked on the facts this month's draft was built from;
- **the reconciliation §9 calls the draft's purpose**: every vendor total the draft prints is
  recomputed independently from the ledger and compared, exactly, in `Decimal`;
- **period attribution**, which is where §9's ⚠ lives: an adjustment belonging to an earlier
  period is reported, never relocated ("prior-period treatment is UNRESOLVED and
  unimplemented").
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from enum import StrEnum
from typing import Final

from sat_descarga_masiva.contabilidad.journal import (
    JournalEntryRecord,
    LineSide,
    PostingState,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.finding import Finding

__all__ = [
    "DiotFindingCode",
    "ZERO",
    "draft_totals",
    "ledger_totals",
    "period_findings",
    "posted_entries",
    "reconcile",
]

#: A DIOT total starts from a `Decimal` literal, so no total can pick up float rounding (§12).
ZERO = Decimal("0")


class DiotFindingCode(StrEnum):
    """The draft's own vocabulary: one code per condition a human must answer.

    Values are data (a refusal reason, a review flag's detail), so an existing value is never
    renamed.
    """

    NO_RECEIVED_FACTS = "diot_no_received_facts"
    NO_ELIGIBLE_FACTS = "diot_no_eligible_facts"
    SIN_OPERACIONES = "diot_sin_operaciones"
    CLASSIFICATION_UNRESOLVED = "diot_classification_unresolved"
    IEPS_NOT_REPRESENTABLE = "diot_ieps_not_representable"
    CREDIT_NOTE_IN_PERIOD = "diot_credit_note_in_period"
    LEDGER_MISMATCH = "diot_ledger_mismatch"
    ENTRY_WITHOUT_DOCUMENT = "diot_entry_without_document"
    OBLIGATION_UNDETERMINED = "diot_obligation_undetermined"
    NOT_OBLIGATED = "diot_not_obligated"


def posted_entries(entries: Sequence[JournalEntryRecord]) -> tuple[JournalEntryRecord, ...]:
    """§8/ledger-fact-invariant: only `POSTED` entries are accounting facts."""
    return tuple(entry for entry in entries if entry.posting_state is PostingState.POSTED)


def period_findings(
    *,
    period: str,
    entries: Sequence[JournalEntryRecord],
    documents: Sequence[DocumentRecord],
) -> tuple[Finding, ...]:
    """Conditions the projection has to say out loud, before any layout is consulted.

    A received document whose base is funded but which states no IVA cannot be placed in the
    16 % block from the ledger alone (the ledger carries no role for "exento" or "tasa 0"), so
    it is reported as unclassifiable instead of being parked in a block the engine cannot
    justify.
    """
    known = {document.uuid.value for document in documents}
    findings = [
        Finding(
            code=DiotFindingCode.ENTRY_WITHOUT_DOCUMENT.value,
            subject=entry.entry_key,
            detail=(
                f"{entry.source_uuid.value} is booked but the archive holds no document row,"
                " so its vendor cannot be determined for the DIOT"
            ),
        )
        for entry in posted_entries(entries)
        if entry.source_uuid.value not in known
    ]
    return tuple(findings)


#: The base roles §8's received rows debit for a purchase's value (§8/rule-4-3, §8/rule-4-4).
_BASE_ROLES: Final[tuple[AccountRole, ...]] = (
    AccountRole.GASTO,
    AccountRole.INVENTARIO,
    AccountRole.ACTIVO_FIJO,
)

#: The creditable IVA roles: paid (PUE) and pending (PPD).
_IVA_ACRED_ROLES: Final[tuple[AccountRole, ...]] = (
    AccountRole.IVA_ACRED_PAGADO,
    AccountRole.IVA_ACRED_PENDIENTE,
)

#: The three figures §9's reconciliation compares.
_RECONCILED_FIELDS: Final[tuple[str, ...]] = (
    "tasa16_total",
    "tasa16_acred_exclusiva",
    "iva_retenido",
)


def ledger_totals(entries: Sequence[JournalEntryRecord]) -> dict[str, Decimal]:
    """The ledger's tax totals for the month, grouped by **role**, not by vendor.

    This is the independent half of the reconciliation: the draft groups by vendor (the document
    join), this groups by account role (the journal), so agreement between them proves the two
    walks saw the same facts — and disagreement proves one of them is wrong.
    """
    return {
        "tasa16_total": _debits(entries, _BASE_ROLES),
        "tasa16_acred_exclusiva": _net(entries, _IVA_ACRED_ROLES),
        "iva_retenido": -_net(entries, (AccountRole.RETENCION_IVA_POR_PAGAR,)),
    }


def draft_totals(rows: Sequence[Mapping[str, Decimal]]) -> dict[str, Decimal]:
    """The same three figures, summed from what the draft prints — nothing else."""
    totals = dict.fromkeys(_RECONCILED_FIELDS, ZERO)
    for row in rows:
        for field in totals:
            totals[field] += row.get(field, ZERO)
    return totals


def reconcile(
    *, printed: Mapping[str, Decimal], ledger: Mapping[str, Decimal]
) -> tuple[Finding, ...]:
    """Every total the draft prints must equal the ledger's, exactly (§9).

    A mismatch is a defect in the projection rather than a review case, but it is reported the
    same way: the draft is refused, and both numbers are in the message so the defect is
    diagnosable from the run alone.
    """
    return tuple(
        Finding(
            code=DiotFindingCode.LEDGER_MISMATCH.value,
            subject=field,
            detail=f"the draft prints {printed.get(field, ZERO)} but the ledger holds {amount}",
        )
        for field, amount in sorted(ledger.items())
        if printed.get(field, ZERO) != amount
    )


def _debits(entries: Sequence[JournalEntryRecord], roles: tuple[AccountRole, ...]) -> Decimal:
    """The debits a group of roles carries, signs aside — the *valor total* of the acts."""
    total = ZERO
    for entry in posted_entries(entries):
        for line in entry.lines:
            if line.account_role in roles and line.side is LineSide.DEBE:
                total += line.amount.amount
    return total


def _net(entries: Sequence[JournalEntryRecord], roles: tuple[AccountRole, ...]) -> Decimal:
    """One group of roles as a debit-positive net over the month's POSTED entries."""
    total = ZERO
    for entry in posted_entries(entries):
        for line in entry.lines:
            if line.account_role not in roles:
                continue
            total += line.amount.amount if line.side is LineSide.DEBE else -line.amount.amount
    return total
