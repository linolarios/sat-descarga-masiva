"""One client-period as §11 M4's nine sheets — pure, deterministic, `Decimal`-only.

Inputs are the facts the ledger already holds: the period's journal records, the client's
document projection, the versioned chart and (optionally) the review state a caller read for
the subjects it cares about. Output is an `AccountingWorkbook`, which is data — no file is
written here, and no `openpyxl` is imported (§4 rules 5 and 7).

Three invariants shape every sheet:

- **§8/ledger-fact-invariant.** Only `POSTED` entries are accounting facts, so only they feed
  `Auxiliar_*` and `Resumen_IVA`. `PROPOSED`/`SKIPPED` rows are printed in `Asientos` (with
  their state) because the audit trail is the point, and in `Requiere_Revision`, because that
  is where a human looks.
- **§8a/mapping-config.** Each leg prints the account it was *posted to*
  (``resolved_account``), never one resolved again from today's chart: re-resolving would let
  a chart change rewrite history in a report.
- **§12.** Every amount is a `Decimal`; nothing is rounded here, because a report that rounded
  would no longer agree with the ledger it is explaining.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from sat_descarga_masiva.application.ports.accounting import AccountMapping
from sat_descarga_masiva.contabilidad.journal import (
    JournalEntryRecord,
    JournalLineRecord,
    LineSide,
    PostingState,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.finding import Finding
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.review import ReviewFlag
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.export.validation import (
    ZERO,
    ExportFindingCode,
    entry_total,
    period_findings,
    posted_entries,
)
from sat_descarga_masiva.export.workbook import AccountingWorkbook, Row, Sheet
from sat_descarga_masiva.fiscal.period import fiscal_month

__all__ = ["PeriodReport", "project_period", "HEADERS"]

#: The columns of each sheet, in §11 M4's sheet order.
HEADERS: Final[Mapping[str, tuple[str, ...]]] = {
    "CFDIs_Raw": (
        "uuid",
        "tipo",
        "version",
        "perspectiva",
        "emisor",
        "receptor",
        "moneda",
        "hash_fuente",
        "estado_contable",
    ),
    "Asientos": (
        "fecha",
        "asiento",
        "regla",
        "estado",
        "uuid",
        "cuenta",
        "rol",
        "cargo",
        "abono",
        "supuestos",
    ),
    "Auxiliar_Clientes": (
        "fecha",
        "uuid",
        "tercero",
        "cuenta",
        "rol",
        "cargo",
        "abono",
        "saldo",
    ),
    "Auxiliar_Proveedores": (
        "fecha",
        "uuid",
        "tercero",
        "cuenta",
        "rol",
        "cargo",
        "abono",
        "saldo",
    ),
    "Resumen_IVA": ("rol", "cuenta", "cargo", "abono", "neto", "movimientos"),
    "Catalogo_Sin_Asiento": (
        "uuid",
        "tipo",
        "perspectiva",
        "emisor",
        "receptor",
        "hash_fuente",
    ),
    "Requiere_Revision": ("sujeto", "tipo", "estado", "uuid", "regla", "motivo"),
    "Reconciliacion": ("comprobacion", "valor", "estado", "detalle"),
    "Politicas_Aplicadas": (
        "mapping_version",
        "policy_version",
        "regla",
        "regla_version",
        "asientos",
        "supuestos",
        "valuacion",
    ),
}

#: Roles a client-side sub-ledger prints: §8's issued rows plus the retentions they create.
_CLIENT_ROLES: Final[tuple[AccountRole, ...]] = (
    AccountRole.INGRESOS,
    AccountRole.CLIENTES,
    AccountRole.CLEARING,
    AccountRole.IVA_TRASLADADO_COBRADO,
    AccountRole.IVA_TRASLADADO_NO_COBRADO,
    AccountRole.RETENCION_IVA_POR_COBRAR,
    AccountRole.RETENCION_ISR_POR_COBRAR,
)

#: Roles a vendor sub-ledger prints: §8's received rows plus the retentions they create.
_VENDOR_ROLES: Final[tuple[AccountRole, ...]] = (
    AccountRole.GASTO,
    AccountRole.INVENTARIO,
    AccountRole.ACTIVO_FIJO,
    AccountRole.PROVEEDORES,
    AccountRole.CLEARING,
    AccountRole.IVA_ACRED_PAGADO,
    AccountRole.IVA_ACRED_PENDIENTE,
    AccountRole.RETENCION_IVA_POR_PAGAR,
    AccountRole.RETENCION_ISR_POR_PAGAR,
    AccountRole.PAGOS_NO_APLICADOS,
)

#: Every tax role `Resumen_IVA` sums. IEPS is kept separate from IVA (§8/taxes) but reported
#: beside it, because it is the other tax the ledger can name.
_TAX_ROLES: Final[tuple[AccountRole, ...]] = (
    AccountRole.IVA_TRASLADADO_COBRADO,
    AccountRole.IVA_TRASLADADO_NO_COBRADO,
    AccountRole.IVA_ACRED_PAGADO,
    AccountRole.IVA_ACRED_PENDIENTE,
    AccountRole.RETENCION_IVA_POR_COBRAR,
    AccountRole.RETENCION_IVA_POR_PAGAR,
    AccountRole.IEPS_TRASLADADO,
    AccountRole.IEPS_ACREDITABLE,
)


def _headers(name: str) -> tuple[str, ...]:
    return HEADERS[name]


@dataclass(frozen=True)
class PeriodReport:
    """A projected period: the workbook and the checks it printed while building it."""

    workbook: AccountingWorkbook
    findings: tuple[Finding, ...] = ()

    @property
    def file_name(self) -> str:
        """§11 M4's output name, taken from the workbook it was written for."""
        return self.workbook.file_name


def project_period(  # noqa: PLR0913 (each argument is one fact the projection reads)
    *,
    period: str,
    client_rfc: Rfc,
    entries: Sequence[JournalEntryRecord],
    documents: Sequence[DocumentRecord],
    mapping: AccountMapping,
    review_flags: Mapping[str, tuple[ReviewFlag, ...]] | None = None,
) -> PeriodReport:
    """Build §11 M4's nine sheets for one client and period.

    ``review_flags`` is keyed by the subject id the ledger keys review state by — a UUID for a
    document, an ``entry_key`` for an entry — so the projection never queries a store and the
    caller decides how much review state to read.

    ``documents`` is the client's **whole archive**, and it is deliberately not narrowed: it is
    the *lookup* a report resolves references through (an entry's counterparty, the
    entry-without-document join), and a counterparty may legitimately be a document of another
    period. What the archive *listing* prints is period-scoped instead, by each document's own
    ``fecha`` (§8a/fiscal-document-fecha): an April document is never printed in May's workbook,
    and a document with no date belongs to no period at all.
    """
    ordered = _ordered(entries)
    index = {document.uuid.value: document for document in documents}
    in_period = _documents_of(period, documents)
    findings = period_findings(period=period, entries=ordered, documents=documents)
    sheets = (
        _raw_sheet(ordered, index),
        _journal_sheet(ordered),
        _auxiliar_sheet("Auxiliar_Clientes", _CLIENT_ROLES, ordered, index),
        _auxiliar_sheet("Auxiliar_Proveedores", _VENDOR_ROLES, ordered, index),
        _iva_sheet(ordered),
        _sin_asiento_sheet(ordered, in_period),
        _review_sheet(
            ordered,
            review_flags or {},
            period_documents=frozenset(document.uuid.value for document in in_period),
        ),
        _reconciliation_sheet(period, ordered, in_period, findings),
        _policy_sheet(ordered, mapping),
    )
    return PeriodReport(
        workbook=AccountingWorkbook(client_rfc=client_rfc.value, period=period, sheets=sheets),
        findings=findings,
    )


def _documents_of(period: str, documents: Sequence[DocumentRecord]) -> tuple[DocumentRecord, ...]:
    """The archive rows whose own fiscal month is this workbook's — the only ones it may list.

    The period comes from the document's own header ``Fecha`` (§8a/fiscal-document-fecha), never
    from when the row was written. A document whose source states no parsable date has no period,
    so no workbook claims it.
    """
    return tuple(document for document in documents if _fiscal_period(document) == period)


def _fiscal_period(document: DocumentRecord) -> str | None:
    """The ``YYYY-MM`` a document belongs to, or ``None`` when it states no date."""
    return None if document.fecha is None else fiscal_month(document.fecha)


def _ordered(entries: Sequence[JournalEntryRecord]) -> tuple[JournalEntryRecord, ...]:
    """The total order the report is written in, whatever order the adapter answered in.

    ``(entry_date, recorded_at, entry_key)`` mirrors the adapters' own reader so a golden
    workbook survives a change of store.
    """
    return tuple(
        sorted(entries, key=lambda item: (item.entry_date, item.recorded_at, item.entry_key))
    )


def _counterparty(entry: JournalEntryRecord, index: Mapping[str, DocumentRecord]) -> str:
    """The third party of one entry, from the document's own perspective (§6/§8).

    An issued comprobante's third party is its receiver, a received one's is its issuer; when
    the archive has no row for the UUID the cell stays empty rather than guessing —
    `Reconciliacion` already reports the missing document.
    """
    document = index.get(entry.source_uuid.value)
    if document is None:
        return ""
    if document.perspective is Perspective.RECIBIDO:
        return document.emisor_rfc.value
    if document.receptor_rfc is None:
        return ""
    return document.receptor_rfc.value


def _accounting_state(entry: JournalEntryRecord) -> str:
    return entry.posting_state.value


def _raw_sheet(entries: Sequence[JournalEntryRecord], index: Mapping[str, DocumentRecord]) -> Sheet:
    """The documents this period's ledger touched, with their accounting state.

    Identity only, as §4 defines the document projection (no amounts, no status): the amounts
    live in `Asientos`, and a document's fiscal status is a metadata fact, not a projection
    column.
    """
    state_by_uuid: dict[str, str] = {}
    for entry in entries:
        state_by_uuid.setdefault(entry.source_uuid.value, _accounting_state(entry))
    rows: list[Row] = []
    for uuid, state in sorted(state_by_uuid.items()):
        document = index.get(uuid)
        if document is None:
            continue
        receiver = document.receptor_rfc
        rows.append(
            Row(
                values=(
                    uuid,
                    document.tipo,
                    document.version,
                    document.perspective.value,
                    document.emisor_rfc.value,
                    "" if receiver is None else receiver.value,
                    document.moneda or "",
                    document.source_hash,
                    state,
                )
            )
        )
    return Sheet(name="CFDIs_Raw", headers=_headers("CFDIs_Raw"), rows=tuple(rows))


def _journal_sheet(entries: Sequence[JournalEntryRecord]) -> Sheet:
    """Every leg the period booked, with the state of the entry it belongs to."""
    rows: list[Row] = []
    for entry in entries:
        assumptions = ",".join(assumption.value for assumption in entry.assumptions)
        lines = _ordered_lines(entry)
        if not lines:
            # §8/skipped-vs-needs-review: a skip posts nothing, so it has no legs — but it *is*
            # a decision, and a report that dropped it would hide the one row a reader asks
            # about ("why is this CFDI not in my books?").
            rows.append(
                Row(
                    values=(
                        entry.entry_date.isoformat(),
                        entry.entry_key,
                        entry.rule_id,
                        _accounting_state(entry),
                        entry.source_uuid.value,
                        "",
                        "",
                        None,
                        None,
                        assumptions,
                    )
                )
            )
            continue
        rows.extend(
            Row(
                values=(
                    entry.entry_date.isoformat(),
                    entry.entry_key,
                    entry.rule_id,
                    _accounting_state(entry),
                    entry.source_uuid.value,
                    line.resolved_account or "",
                    line.account_role.value,
                    line.amount.amount if line.side is LineSide.DEBE else None,
                    line.amount.amount if line.side is LineSide.HABER else None,
                    assumptions,
                )
            )
            for line in lines
        )
    debe = sum((entry_total(entry, LineSide.DEBE) for entry in posted_entries(entries)), ZERO)
    haber = sum((entry_total(entry, LineSide.HABER) for entry in posted_entries(entries)), ZERO)
    return Sheet(
        name="Asientos",
        headers=_headers("Asientos"),
        rows=tuple(rows),
        totals=(("debe_posted", debe), ("haber_posted", haber)),
    )


def _ordered_lines(entry: JournalEntryRecord) -> tuple[JournalLineRecord, ...]:
    return tuple(sorted(entry.lines, key=lambda line: line.ordinal))


def _auxiliar_sheet(
    name: str,
    roles: tuple[AccountRole, ...],
    entries: Sequence[JournalEntryRecord],
    index: Mapping[str, DocumentRecord],
) -> Sheet:
    """One third party's movements per account, with a running balance (§11 M4).

    Movements only: §8 puts opening balances behind an `OpeningBalanceProvider` and forbids
    deriving them from CFDI, so the balance column starts at the period's first movement and
    `Reconciliacion` says so in words.
    """
    balances: dict[str, Decimal] = {}
    rows: list[Row] = []
    for entry in posted_entries(entries):
        if entry.posting_state is not PostingState.POSTED:  # pragma: no cover - posted_entries
            continue
        for line in _ordered_lines(entry):
            if line.account_role not in roles:
                continue
            account = line.resolved_account or ""
            cargo = line.amount.amount if line.side is LineSide.DEBE else ZERO
            abono = line.amount.amount if line.side is LineSide.HABER else ZERO
            balances[account] = balances.get(account, ZERO) + cargo - abono
            rows.append(
                Row(
                    values=(
                        entry.entry_date.isoformat(),
                        entry.source_uuid.value,
                        _counterparty(entry, index),
                        account,
                        line.account_role.value,
                        cargo,
                        abono,
                        balances[account],
                    )
                )
            )
    return Sheet(name=name, headers=_headers(name), rows=tuple(rows))


def _iva_sheet(entries: Sequence[JournalEntryRecord]) -> Sheet:
    """`Resumen_IVA`: each tax role's cargo, abono and net for the period's POSTED facts."""
    rows: list[Row] = []
    for role in _TAX_ROLES:
        cargo = ZERO
        abono = ZERO
        count = 0
        accounts: dict[str, None] = {}
        for entry in posted_entries(entries):
            for line in entry.lines:
                if line.account_role is not role:
                    continue
                if line.side is LineSide.DEBE:
                    cargo += line.amount.amount
                else:
                    abono += line.amount.amount
                count += 1
                accounts[line.resolved_account or ""] = None
        if not count:
            continue
        rows.append(
            Row(
                values=(
                    role.value,
                    ",".join(sorted(accounts)),
                    cargo,
                    abono,
                    cargo - abono,
                    count,
                )
            )
        )
    return Sheet(
        name="Resumen_IVA",
        headers=_headers("Resumen_IVA"),
        rows=tuple(rows),
        totals=(
            (
                "neto_iva_trasladado",
                sum(
                    (
                        _net(entries, role)
                        for role in (
                            AccountRole.IVA_TRASLADADO_COBRADO,
                            AccountRole.IVA_TRASLADADO_NO_COBRADO,
                        )
                    ),
                    ZERO,
                ),
            ),
            (
                "neto_iva_acreditable",
                sum(
                    (
                        _net(entries, role)
                        for role in (
                            AccountRole.IVA_ACRED_PAGADO,
                            AccountRole.IVA_ACRED_PENDIENTE,
                        )
                    ),
                    ZERO,
                ),
            ),
        ),
    )


def _net(entries: Sequence[JournalEntryRecord], role: AccountRole) -> Decimal:
    """One role's net (cargo − abono) across the period's POSTED entries."""
    total = ZERO
    for entry in posted_entries(entries):
        for line in entry.lines:
            if line.account_role is not role:
                continue
            total += line.amount.amount if line.side is LineSide.DEBE else -line.amount.amount
    return total


def _sin_asiento_sheet(
    entries: Sequence[JournalEntryRecord], documents: Sequence[DocumentRecord]
) -> Sheet:
    """The period's documents the ledger holds no record for at all (§11 M4).

    Period-scoped like the rest of the workbook: every row is a document whose own header states
    this period's month — a CFDI that never became an accounting fact *in its own month*: out of
    scope, a cancellation before posting, or a refusal. A document of another month is not the
    reader's question here; it belongs to that month's workbook.

    ``documents`` arrives already filtered by `_documents_of`; the ``booked`` set is this
    period's entries, so a document booked in this month is a fact and not a catalog row.
    """
    booked = {entry.source_uuid.value for entry in entries}
    rows = tuple(
        Row(
            values=(
                document.uuid.value,
                document.tipo,
                document.perspective.value,
                document.emisor_rfc.value,
                "" if document.receptor_rfc is None else document.receptor_rfc.value,
                document.source_hash,
            )
        )
        for document in sorted(documents, key=lambda item: item.uuid.value)
        if document.uuid.value not in booked
    )
    return Sheet(name="Catalogo_Sin_Asiento", headers=_headers("Catalogo_Sin_Asiento"), rows=rows)


def _review_sheet(
    entries: Sequence[JournalEntryRecord],
    flags: Mapping[str, tuple[ReviewFlag, ...]],
    *,
    period_documents: frozenset[str],
) -> Sheet:
    """`Requiere_Revision`: what is not an accounting fact, and what carries an open flag.

    Two kinds of row, both audit facts: an entry whose state is not `POSTED`
    (§8/posting-state-vs-review-state: `PROPOSED` is a refusal, `SKIPPED` is out of scope), and
    each review flag the caller read for a subject, with the reason a human decides on.

    The all-states rule crosses periods — a flag is opened whenever its cause is found — but the
    *workbook* is one period, so a subject is printed only when it belongs to it: an entry of the
    period's own ledger, or a document whose own `fecha` falls in the period. A flag on another
    month's document is that month's business.
    """
    rows: list[Row] = [
        Row(
            values=(
                "asiento",
                "asiento",
                entry.posting_state.value,
                entry.source_uuid.value,
                entry.rule_id,
                "not an accounting fact (§8/ledger-fact-invariant)",
            )
        )
        for entry in entries
        if entry.posting_state is not PostingState.POSTED
    ]
    booked = {entry.entry_key for entry in entries}
    for subject, subject_flags in sorted(flags.items()):
        if subject not in booked and subject not in period_documents:
            continue
        for flag in subject_flags:
            rows.append(
                Row(
                    values=(
                        subject,
                        "bandera",
                        flag.state.value,
                        subject if _is_uuid(subject) else "",
                        "",
                        f"{flag.flag_type.value}: {flag.reason}",
                    )
                )
            )
    return Sheet(name="Requiere_Revision", headers=_headers("Requiere_Revision"), rows=tuple(rows))


#: A CFDI UUID is written as 36 characters with four dashes; this is a shape test for a
#: *display* decision (which column a subject id came from), never an identity check.
_UUID_LENGTH: Final[int] = 36
_UUID_DASHES: Final[int] = 4


def _is_uuid(value: str) -> bool:
    """Is this subject id a CFDI UUID? Shape only: 36 characters and four dashes."""
    return len(value) == _UUID_LENGTH and value.count("-") == _UUID_DASHES


def _reconciliation_sheet(
    period: str,
    entries: Sequence[JournalEntryRecord],
    documents: Sequence[DocumentRecord],
    findings: Sequence[Finding],
) -> Sheet:
    """`Reconciliacion`: the period's own arithmetic, and what this tier cannot compute.

    The opening-balance identities of §8 are printed as `not_computed` with the reason, never
    as a zero: a report that showed ``0`` for a figure it never computed would be lying in the
    one row a reader is most likely to trust.

    ``documents`` is the period's own archive — the rows whose header states this month — so the
    document count is a fact about the workbook, not about every month the installation holds.
    """
    posted = posted_entries(entries)
    debe = sum((entry_total(entry, LineSide.DEBE) for entry in posted), ZERO)
    haber = sum((entry_total(entry, LineSide.HABER) for entry in posted), ZERO)
    rows: list[Row] = [
        Row(("asientos_posteados", Decimal(len(posted)), "ok", "POSTED entries of the period")),
        Row(("suma_debe", debe, "ok" if debe == haber else "unbalanced", "Debe of POSTED")),
        Row(("suma_haber", haber, "ok" if debe == haber else "unbalanced", "Haber of POSTED")),
        Row(
            (
                "documentos_del_periodo",
                Decimal(len(documents)),
                "ok",
                "documents whose own Fecha is in this period",
            )
        ),
        Row(
            (
                "saldos_iniciales",
                None,
                "not_computed",
                "§8: opening balances come from an OpeningBalanceProvider, never from CFDI —"
                " this report is movements-only",
            )
        ),
        Row(
            (
                "conciliacion_bancaria",
                None,
                "not_computed",
                "§8a: ASSUMED_PUE → SUPPORTED_BY_BANK needs bank data, which is out of scope",
            )
        ),
        Row(("periodo", None, "ok", period)),
    ]
    rows.extend(
        Row((finding.code, None, "finding", f"{finding.subject}: {finding.detail}"))
        for finding in findings
        if finding.code != ExportFindingCode.NO_POSTED_FACTS.value
    )
    return Sheet(name="Reconciliacion", headers=_headers("Reconciliacion"), rows=tuple(rows))


def _policy_sheet(entries: Sequence[JournalEntryRecord], mapping: AccountMapping) -> Sheet:
    """`Politicas_Aplicadas`: which decisions the period was booked under (§8a).

    Read from each record's own columns, the ones the gate and the fingerprint name.
    fingerprint), so the sheet explains a posting without today's chart — plus the roles today's
    mapping leaves unresolved, which is the one thing the *current* chart is the authority on.
    """
    groups: dict[tuple[str, str, str, str], list[JournalEntryRecord]] = {}
    for entry in entries:
        key = (entry.mapping_version, entry.policy_version, entry.rule_id, entry.rule_version)
        groups.setdefault(key, []).append(entry)
    rows = tuple(
        Row(
            values=(
                mapping_version,
                policy_version,
                rule_id,
                rule_version,
                len(group),
                ",".join(
                    sorted(
                        {assumption.value for entry in group for assumption in entry.assumptions}
                    )
                ),
                ",".join(
                    sorted(
                        {
                            f"{entry.valuation_date}/{entry.valuation_source}/"
                            f"{entry.valuation_rate}"
                            for entry in group
                            if entry.valuation_date is not None
                            and entry.valuation_source is not None
                        }
                    )
                ),
            )
        )
        for (mapping_version, policy_version, rule_id, rule_version), group in sorted(
            groups.items()
        )
    )
    unresolved = mapping.unresolved(AccountRole)
    if unresolved:
        rows = (
            *rows,
            Row(
                values=(
                    mapping.mapping_version,
                    "",
                    "unresolved_roles",
                    "",
                    len(unresolved),
                    ",".join(role.value for role in unresolved),
                    "",
                )
            ),
        )
    return Sheet(name="Politicas_Aplicadas", headers=_headers("Politicas_Aplicadas"), rows=rows)
