"""Dangling references in the database, classified instead of guessed at (§4, §7).

SQLite foreign keys are not enforced in this repository (the M2-E convention), so a row can cite
a parent that is not there. That is not automatically a defect, and this module is the reason the
distinction is written down rather than re-argued every time somebody looks at a dev database:

``HISTORICAL``
    A reference to a **run** that no longer exists: ``documents.last_run_id``,
    ``download_jobs.pipeline_run_id``. Before M7 a Process run's id was ``process-YYYY-MM`` —
    month and nothing else — so two clients processing one month shared a primary key and the
    second upsert overwrote the first run row. :func:`~sat_descarga_masiva.infrastructure.
    persistence.sqlite.upgrade_run_identities` deliberately leaves the survivor's dependents
    pointing at the lost id: *a dangling reference to the right taxpayer is the honest outcome*.
    So this class is reported and **is not** something to clean up — deleting the document or the
    job to silence it would destroy the evidence the run produced.

``BROKEN``
    A reference to a parent that a writer in this repository always writes in the same
    transaction: a journal leg without its entry, a posting snapshot without its entry, a review
    flag that closes a flag which does not exist, a profile's obligations without the profile
    version. Nothing in the code can produce these, so they mean the file was edited, truncated
    or written by something else — genuinely invalid, and safe to name.

``UNKNOWN_TAXPAYER``
    Rows whose ``contributor_rfc``/``client_rfc`` has no folder under the data root. The rows are
    not invalid — the folder may live elsewhere, or have been renamed — so this class is
    informational: it explains *why* a launch that finds no taxpayer still has rows on disk.

Nothing here deletes anything. The one destructive operation this package offers is
``composition.inspect_database --reset``, which removes the database *file* and says so, because
a dev database is disposable and a selective repair of a half-written one is not worth the risk.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "BROKEN",
    "HISTORICAL",
    "UNKNOWN_TAXPAYER",
    "Finding",
    "IntegrityReport",
    "ReferenceClass",
    "inspect_database",
]


class ReferenceClass(StrEnum):
    """What a dangling reference means, and therefore what to do about it."""

    HISTORICAL = "historical"
    BROKEN = "broken"
    UNKNOWN_TAXPAYER = "unknown_taxpayer"
    STALE_SCHEMA = "stale_schema"


#: The class names, so a caller never spells one out.
HISTORICAL = ReferenceClass.HISTORICAL
BROKEN = ReferenceClass.BROKEN
UNKNOWN_TAXPAYER = ReferenceClass.UNKNOWN_TAXPAYER
#: Not a dangling reference at all: a file whose *shape* predates this build (schema v7). Its
#: rows are intact and unaddressable, which is what "orphan data" looked like from outside.
STALE_SCHEMA = ReferenceClass.STALE_SCHEMA


@dataclass(frozen=True)
class Finding:
    """One class of dangling reference, with a count and a few example keys."""

    reference: ReferenceClass
    table: str
    column: str
    references: str
    rows: int
    examples: tuple[str, ...]

    @property
    def blocks_release(self) -> bool:
        """A defect in the data, or a file this build cannot read at all."""
        return self.reference in {ReferenceClass.BROKEN, ReferenceClass.STALE_SCHEMA}


@dataclass(frozen=True)
class IntegrityReport:
    """Every class found, plus whether anything is genuinely broken."""

    findings: tuple[Finding, ...]

    @property
    def broken(self) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.blocks_release)

    @property
    def clean(self) -> bool:
        return not self.broken


@dataclass(frozen=True)
class _Reference:
    """One convention-kept reference: a column that must name a parent row."""

    table: str
    column: str
    parent: str
    parent_column: str
    kind: ReferenceClass


#: The references this schema keeps by convention. One table, so a new column is a line here
#: rather than a new query somewhere else.
#:
#: ``documents``/``download_jobs`` are ``HISTORICAL``: their run may be gone because a pre-M7
#: overwrite destroyed it, and the row that cites it is still the right taxpayer's valid record.
#: The rest are ``BROKEN``: no writer in this repository can leave them parentless.
_REFERENCES: tuple[_Reference, ...] = (
    _Reference("documents", "last_run_id", "pipeline_runs", "run_id", HISTORICAL),
    _Reference("download_jobs", "pipeline_run_id", "pipeline_runs", "run_id", HISTORICAL),
    _Reference("review_flags", "closes_flag_id", "review_flags", "flag_id", BROKEN),
    _Reference("journal_lines", "entry_key", "journal_entries", "entry_key", BROKEN),
    _Reference("posting_snapshot", "entry_key", "journal_entries", "entry_key", BROKEN),
    _Reference(
        "profile_obligaciones",
        "profile_version",
        "contributor_profiles",
        "profile_version",
        BROKEN,
    ),
)

#: The taxpayer column on each table that has one, for the informational class.
_TAXPAYER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("documents", "contributor_rfc"),
    ("download_jobs", "client_rfc"),
    ("download_cursors", "client_rfc"),
    ("contributor_profiles", "client_rfc"),
    ("journal_entries", "contributor_rfc"),
    ("pipeline_runs", "client_rfc"),
)

_EXAMPLES = 3


def inspect_database(
    conn: sqlite3.Connection, *, known_taxpayers: tuple[str, ...] | None = None
) -> IntegrityReport:
    """Every dangling reference the schema keeps by convention, classified.

    ``known_taxpayers`` is the folders the data root holds. Given, the report adds the
    informational class for rows whose taxpayer has no folder; omitted (a bare database file
    with no root to compare against), that class is not reported at all rather than reported
    wrongly.
    """
    findings = [_reference_finding(conn, reference) for reference in _REFERENCES]
    if known_taxpayers is not None:
        findings.extend(_unknown_taxpayer_findings(conn, known_taxpayers))
    stale = _stale_schema_finding(conn)
    if stale is not None:
        findings.append(stale)
    return IntegrityReport(findings=tuple(finding for finding in findings if finding.rows > 0))


def _stale_schema_finding(conn: sqlite3.Connection) -> Finding | None:
    """The file's shape, when it predates the composite document key (§4/§7).

    This is the answer to "the database has orphan data": the rows exist and the *build* cannot
    address them, because ``documents`` is keyed by ``uuid`` alone and every read filters on
    ``contributor_rfc``. Reported as one finding rather than as one row per document, and it is
    a defect — the file must be reset, not repaired.
    """
    if not _has_table(conn, "documents"):
        return None
    if "contributor_rfc" in _column_names(conn, "documents"):
        return None
    documents = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    return Finding(
        reference=STALE_SCHEMA,
        table="documents",
        column="contributor_rfc",
        references="schema v7's composite key",
        rows=int(documents),
        examples=(),
    )


def _reference_finding(conn: sqlite3.Connection, reference: _Reference) -> Finding:
    """Rows in ``table`` whose ``column`` names nothing in ``parent``."""
    table, column = reference.table, reference.column
    if not _has_column(conn, table, column) or not _has_table(conn, reference.parent):
        return Finding(
            reference=reference.kind,
            table=table,
            column=column,
            references=reference.parent,
            rows=0,
            examples=(),
        )
    sql = (
        f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL AND {column} NOT IN "
        f"(SELECT {reference.parent_column} FROM {reference.parent})"
    )
    values = [str(row[0]) for row in conn.execute(sql)]
    return Finding(
        reference=reference.kind,
        table=table,
        column=column,
        references=f"{reference.parent}.{reference.parent_column}",
        rows=len(values),
        examples=tuple(sorted(values)[:_EXAMPLES]),
    )


def _unknown_taxpayer_findings(conn: sqlite3.Connection, known: tuple[str, ...]) -> list[Finding]:
    """Rows whose taxpayer has no folder under the data root — informational, never broken."""
    findings: list[Finding] = []
    placeholders = ", ".join("?" for _ in known)
    for table, column in _TAXPAYER_COLUMNS:
        if not _has_column(conn, table, column):
            continue
        sql = f"SELECT DISTINCT {column} FROM {table}"
        if placeholders:
            sql += f" WHERE {column} NOT IN ({placeholders})"
        values = [str(row[0]) for row in conn.execute(sql, known)]
        findings.append(
            Finding(
                reference=UNKNOWN_TAXPAYER,
                table=table,
                column=column,
                references="a folder under the data root",
                rows=len(values),
                examples=tuple(sorted(values)[:_EXAMPLES]),
            )
        )
    return findings


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """Whether this database has that column at all — a pre-migration file may not."""
    return column in _column_names(conn, table)


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _has_table(conn, table):
        return set()
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    """Whether the table exists — a file from an older build may have fewer of them."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None
