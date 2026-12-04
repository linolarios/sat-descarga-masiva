"""The month's DIOT draft as data — one row per vendor, from the RECIBIDO ledger (§9).

§9 is specific about the source: **the ledger's RECIBIDO projection, not re-parsed XML**. So a
row is built from `POSTED` entries whose document's own perspective is `RECIBIDO`, grouped by
the issuer — the vendor the tax is claimed against — and nothing here re-reads a CFDI or
re-derives a tax fact.

What the ledger can and cannot say is the design constraint:

- **it can say** the base debited for a purchase (§8's rows 4.3/4.4 put it on `GASTO`,
  `INVENTARIO` or `ACTIVO_FIJO`), the creditable IVA debited (`IVA_ACRED_PAGADO`,
  `IVA_ACRED_PENDIENTE`) and the IVA withheld (`RETENCION_IVA_POR_PAGAR`);
- **it cannot say** whether a purchase was taxed at 16 %, exempt or 0 %: the journal carries a
  role, not a rate. A vendor whose base is funded but whose IVA is zero is therefore reported
  as `diot_classification_unresolved` rather than parked in a block nobody can justify.
- **it cannot represent IEPS either**: the researched layout has no IEPS field, so a receipt
  carrying IEPS is reported and the draft is refused for that month.

A credit note is *netted inside its own period* (§9 ⚠: no prior-period relocation, ever) and the
draft says so in a finding, because a reader must be able to tell a netted month from a clean
one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from sat_descarga_masiva.contabilidad.journal import JournalEntryRecord, LineSide
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.diot.catalogs import MANIFIESTO_SI, THIRD_PARTY_NACIONAL
from sat_descarga_masiva.diot.validation import (
    ZERO,
    DiotFindingCode,
    draft_totals,
    ledger_totals,
    period_findings,
    posted_entries,
    reconcile,
)
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.finding import Finding
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.value_objects import Rfc

__all__ = [
    "DiotProjection",
    "DiotRow",
    "MANIFIESTO_SI",
    "THIRD_PARTY_NACIONAL",
    "diot_file_name",
    "project_month",
]

#: The base roles a received purchase debits (§8/rule-4-3, §8/rule-4-4).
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

#: The withholding role a received document creates (§8/taxes: retentions are explicit legs).
_RETENTION_ROLE: Final[AccountRole] = AccountRole.RETENCION_IVA_POR_PAGAR

#: The IEPS roles — out of scope for the DIOT layout, and reported rather than dropped.
_IEPS_ROLES: Final[tuple[AccountRole, ...]] = (
    AccountRole.IEPS_TRASLADADO,
    AccountRole.IEPS_ACREDITABLE,
)

#: A credit note's comprobante type (§8's E rows).
_EGRESO: Final[str] = "E"


@dataclass(frozen=True)
class DiotRow:
    """One vendor's month: the amounts the draft prints, keyed by *layout field name*.

    Keying by layout name keeps the projection and the file honest with each other: the
    renderer formats what is here and never computes a figure of its own.

    The identification block is carried here too, because §9's row is one *declared third
    party*, not one CFDI: the ledger projection fills it for a national vendor (the only kind
    the books can name), while the defaults let a caller state a foreign or global third party
    explicitly — which is the only way the format's conditional rules (4–7) can ever be
    exercised without re-reading XML.
    """

    vendor_rfc: str
    amounts: Mapping[str, Decimal] = field(default_factory=dict)
    documents: int = 0
    tipo_tercero: str = THIRD_PARTY_NACIONAL
    tipo_operacion: str | None = None
    num_id_fiscal: str = ""
    nombre_extranjero: str = ""
    pais: str = ""
    lugar_jurisdiccion: str = ""
    manifiesto: str = MANIFIESTO_SI

    def amount(self, field_name: str) -> Decimal:
        """The row's amount for a layout field; absent means zero, which is representable."""
        return self.amounts.get(field_name, ZERO)

    def __post_init__(self) -> None:
        for name, amount in self.amounts.items():
            if isinstance(amount, float):
                raise ValueError(f"{name}: a DIOT amount is a Decimal, never a float (§12)")


@dataclass(frozen=True)
class DiotProjection:
    """One client-month draft: its rows, and everything the run has to say about them."""

    period: str
    client_rfc: str
    rows: tuple[DiotRow, ...] = ()
    findings: tuple[Finding, ...] = ()

    @property
    def is_empty(self) -> bool:
        """§9's "sin operaciones": a month with no received facts, which is a real answer."""
        return not self.rows

    @property
    def file_name(self) -> str:
        """§9's output convention: ``<Cliente>_DIOT_<AAAAMM>.txt``."""
        return diot_file_name(self.client_rfc, self.period)


def diot_file_name(client_rfc: str, period: str) -> str:
    """The name §9 fixes for one taxpayer-month: ``<Cliente>_DIOT_<AAAAMM>.txt``.

    Shared with the History screen for the same reason M4's is: the screen derives the
    expected name from the run's own taxpayer and period and then asks the directory
    whether the file is still there. Deterministic by contract, so a re-run of the month
    overwrites it — the file proves a report *exists*, never which run wrote it.
    """
    return f"{client_rfc}_DIOT_{period.replace('-', '')}.txt"


def project_month(
    *,
    period: str,
    client_rfc: Rfc,
    entries: Sequence[JournalEntryRecord],
    documents: Sequence[DocumentRecord],
) -> DiotProjection:
    """Build the month's draft from the ledger, and report what it could not represent."""
    index = {document.uuid.value: document for document in documents}
    received = _received_entries(entries, index)
    findings: list[Finding] = list(
        period_findings(period=period, entries=entries, documents=documents)
    )
    totals: dict[str, dict[str, Decimal]] = {}
    counts: dict[str, int] = {}
    credit_notes: set[str] = set()
    ieps: set[str] = set()
    unclassifiable: set[str] = set()
    for entry in received:
        document = index[entry.source_uuid.value]
        vendor = document.emisor_rfc.value
        bucket = totals.setdefault(
            vendor,
            {
                "tasa16_total": ZERO,
                "tasa16_devoluciones": ZERO,
                "tasa16_acred_exclusiva": ZERO,
                "iva_retenido": ZERO,
            },
        )
        counts[vendor] = counts.get(vendor, 0) + 1
        if document.tipo == _EGRESO:
            credit_notes.add(vendor)
        if _has_role(entry, _IEPS_ROLES):
            ieps.add(vendor)
        base = _magnitude(entry, _BASE_ROLES)
        creditable = _net(entry, _IVA_ACRED_ROLES)
        bucket["tasa16_acred_exclusiva"] += creditable
        bucket["iva_retenido"] += _credit_net(entry, (_RETENTION_ROLE,))
        if document.tipo == _EGRESO:
            bucket["tasa16_devoluciones"] += base
        else:
            bucket["tasa16_total"] += base
        if base != ZERO and creditable == ZERO:
            # The journal names a role, not a rate: a funded base with no creditable IVA could be
            # exenta, tasa 0 or 16 % unaudited, and this month's draft cannot say which.
            unclassifiable.add(vendor)
    rows = tuple(
        DiotRow(vendor_rfc=vendor, amounts=amounts, documents=counts.get(vendor, 0))
        for vendor, amounts in sorted(totals.items())
    )
    findings.extend(
        _classification_findings(sorted(unclassifiable), sorted(credit_notes), sorted(ieps))
    )
    findings.extend(
        reconcile(printed=draft_totals(projection_amounts(rows)), ledger=ledger_totals(entries))
    )
    if not rows:
        findings.append(_empty_month_finding(period=period, entries=entries))
    return DiotProjection(
        period=period,
        client_rfc=client_rfc.value,
        rows=rows,
        findings=tuple(findings),
    )


def _empty_month_finding(*, period: str, entries: Sequence[JournalEntryRecord]) -> Finding:
    """Why the draft has no rows — and *which* kind of empty this month is (§9).

    Two different facts hide behind "no rows", and a reader must be able to tell them apart: a
    month with no POSTED fact at all, and a month whose POSTED facts are all outside this
    report's scope (an issued invoice, say). Neither is an error; both are distinct answers.
    """
    if posted_entries(entries):
        return Finding(
            code=DiotFindingCode.NO_ELIGIBLE_FACTS.value,
            subject=period,
            detail=(
                "the ledger holds POSTED facts for this period but none is a received one this"
                " report can declare, so the draft has no rows"
            ),
        )
    return Finding(
        code=DiotFindingCode.NO_RECEIVED_FACTS.value,
        subject=period,
        detail=(
            "no POSTED received fact in this period — §9's 'sin operaciones' is a real answer,"
            " and the draft has no rows"
        ),
    )


def projection_amounts(rows: Sequence[DiotRow]) -> tuple[Mapping[str, Decimal], ...]:
    """The rows' printed amounts, in row order — the reconciliation's left-hand side."""
    return tuple(row.amounts for row in rows)


def _received_entries(
    entries: Sequence[JournalEntryRecord], index: Mapping[str, DocumentRecord]
) -> tuple[JournalEntryRecord, ...]:
    """The month's POSTED facts about documents the client *received* (§9)."""
    return tuple(
        entry
        for entry in posted_entries(entries)
        if entry.source_uuid.value in index
        and index[entry.source_uuid.value].perspective is Perspective.RECIBIDO
    )


def _net(entry: JournalEntryRecord, roles: tuple[AccountRole, ...]) -> Decimal:
    """One entry's debit-positive net for a group of roles — the creditable IVA of a purchase."""
    total = ZERO
    for line in entry.lines:
        if line.account_role not in roles:
            continue
        total += line.amount.amount if line.side is LineSide.DEBE else -line.amount.amount
    return total


def _credit_net(entry: JournalEntryRecord, roles: tuple[AccountRole, ...]) -> Decimal:
    """One entry's credit-positive net: a withholding is a payable, so its credit is the amount."""
    total = ZERO
    for line in entry.lines:
        if line.account_role not in roles:
            continue
        total += line.amount.amount if line.side is LineSide.HABER else -line.amount.amount
    return total


def _magnitude(entry: JournalEntryRecord, roles: tuple[AccountRole, ...]) -> Decimal:
    """One entry's total movement on a group of roles, signs ignored — the *valor* of the act."""
    total = ZERO
    for line in entry.lines:
        if line.account_role in roles:
            total += line.amount.amount
    return total


def _has_role(entry: JournalEntryRecord, roles: tuple[AccountRole, ...]) -> bool:
    return any(line.account_role in roles for line in entry.lines)


def _classification_findings(
    unclassifiable: Sequence[str], credit_note_vendors: Sequence[str], ieps_vendors: Sequence[str]
) -> tuple[Finding, ...]:
    """What the draft cannot place in a block, said as codes rather than guessed at."""
    findings: list[Finding] = [
        Finding(
            code=DiotFindingCode.CLASSIFICATION_UNRESOLVED.value,
            subject=vendor,
            detail=(
                "a received fact funds a base with no creditable IVA: whether it is 16 %,"
                " exenta or tasa 0 cannot be determined from the journal's roles (§9)"
            ),
        )
        for vendor in unclassifiable
    ]
    findings.extend(
        Finding(
            code=DiotFindingCode.CREDIT_NOTE_IN_PERIOD.value,
            subject=vendor,
            detail=(
                "a recibido CFDI tipo E adjusts this vendor in its own period; §9's"
                " prior-period relocation is UNRESOLVED, so nothing was moved and the"
                " devoluciones columns carry the month's own reduction"
            ),
        )
        for vendor in credit_note_vendors
    )
    findings.extend(
        Finding(
            code=DiotFindingCode.IEPS_NOT_REPRESENTABLE.value,
            subject=vendor,
            detail=(
                "this vendor's receipt carries IEPS and the active layout has no IEPS field,"
                " so the draft cannot represent it (§9)"
            ),
        )
        for vendor in ieps_vendors
    )
    return tuple(findings)
