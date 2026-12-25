"""SQLite adapters for the ledger tables (AGENT.md §4 persistence rule).

Connections are configured with ``row_factory = sqlite3.Row`` so rows are read
by column name (never positional) — keeps mypy --strict honest about the schema.

Schema: M2 introduces the authoritative ``init_schema(conn)`` (§11 M2 adds
tables). Each repository still executes its own defensive
``CREATE TABLE IF NOT EXISTS`` on construction (the M1 convention, which keeps a
bare ``sqlite3.connect(":memory:")`` usable in tests); ``init_schema`` is the
entry point that migrates an existing database — pre-M2 databases carry
``PRAGMA user_version = 0`` because M1 never versioned the schema. Migration only
adds: it never drops, recreates or rewrites existing rows — with one deliberate
exception, :func:`upgrade_run_identities`, which rewrites *run ids* (never the
rows' owners, never accounting facts) so that a database recorded before run ids
named their taxpayer answers to the same identity the application now mints. It
runs on ``open_database``, not inside ``init_schema``, and it is idempotent.

Datetimes are normalized to tz-aware UTC on write so cursor-resume math never
mixes naive and aware timestamps. Money is never stored here as REAL/FLOAT; the
canonical Decimal <-> TEXT codec is
``domain.policy.money.amount_as_text``/``amount_from_text``.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from sat_descarga_masiva.application.ports.accounting import FXSource
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.contabilidad.journal import (
    JournalEntryRecord,
    JournalLineRecord,
    LineSide,
    PostingState,
    decode_assumptions,
    encode_assumptions,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.enums.catalog import Direction, ServiceType
from sat_descarga_masiva.domain.errors import (
    ImmutableRecordConflict,
    ReviewFlagNotFound,
    SourceHashConflict,
)
from sat_descarga_masiva.domain.model.contributor import (
    ContributorProfile,
    ContributorProfileRecord,
    ObligacionFiscal,
    PersonaTipo,
    RegimenFiscal,
    SituacionFiscal,
)
from sat_descarga_masiva.domain.model.csf import CsfArtifact
from sat_descarga_masiva.domain.model.cursor import DownloadCursor
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocumentStatus
from sat_descarga_masiva.domain.model.fiscal_event import FiscalEvent
from sat_descarga_masiva.domain.model.ledger import DownloadJob, JobStatus
from sat_descarga_masiva.domain.model.metadata_snapshot import MetadataSnapshot
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.pipeline_run import (
    PipelineFlow,
    PipelineRun,
    StageReport,
    legacy_process_run_period,
    process_run_id,
)
from sat_descarga_masiva.domain.model.review import (
    ReviewFlag,
    ReviewFlagRecord,
    ReviewFlagState,
    ReviewFlagType,
    ReviewSubjectKind,
)
from sat_descarga_masiva.domain.model.source import SourceIdentity
from sat_descarga_masiva.domain.model.value_objects import RequestId, Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import amount_as_text, amount_from_text

SCHEMA_VERSION = 8
"""SQLite schema version written to ``PRAGMA user_version`` by ``init_schema``.

1 = M1 ledger tables (download_jobs, download_cursors, source_records)
2 = M2 tables (documents, fiscal_events, contributor_profiles, csf_artifacts,
    review_flags, pipeline_runs) + download_jobs.pipeline_run_id
3 = M2-E identity completeness (profile_obligaciones) + a nullable
    contributor_profiles.codigo_postal
4 = M3 accounting facts (metadata_snapshots, journal_entries, journal_lines,
    posting_snapshot) + append-only guards on all four
5 = M3 accounting assumptions: journal_entries.assumptions, the §8/assumed-pue evidence a
    rule presumed (a JSON array of the stable ``AccountingAssumption`` words, ``[]``
    when it presumed nothing)
6 = M3 posting-time account resolution: a nullable journal_lines.resolved_account,
    the §8a/mapping-config account a role resolved to when the leg was posted, so a POSTED
    leg stays explainable without the client's current YAML (NULL on a leg nothing
    was posted to — a PROPOSED/refused audit row)
7 = multi-taxpayer document identity: ``documents`` is keyed by
    ``(contributor_rfc, uuid)`` instead of ``uuid`` alone, because one CFDI belongs to
    two taxpayers' books at once (§4/§7)
8 = the document's own fiscal date: a nullable ``documents.fecha`` (the CFDI header
    ``Fecha``, §8a/fiscal-document-fecha), which is what §11 M4's per-period workbook
    selects a month by. A document with no date belongs to no period

This project is in development and has no production database: a file written by a build
before v7 has the old ``documents`` primary key, and ``CREATE TABLE IF NOT EXISTS`` will
not change it. Such a file must be **deleted** before this build is used — there is no
migration for it, no row copy and no refusal, by decision (a development reset, not a
runtime behaviour). A file written before v8 is refused on open for the same reason in a
different shape: its document rows carry no fiscal date, so its periods would read as empty
rather than as unreadable (``_refuse_undated_documents``).
"""

_CREATE_DOWNLOAD_JOBS = """
CREATE TABLE IF NOT EXISTS download_jobs (
    job_id TEXT PRIMARY KEY,
    client_rfc TEXT NOT NULL,
    service TEXT NOT NULL,
    direction TEXT NOT NULL,
    request_id TEXT NOT NULL,
    query_start TEXT NOT NULL,
    query_end TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    pipeline_run_id TEXT
)
"""

_CREATE_DOWNLOAD_CURSORS = """
CREATE TABLE IF NOT EXISTS download_cursors (
    client_rfc TEXT NOT NULL,
    service TEXT NOT NULL,
    direction TEXT NOT NULL,
    query_start TEXT NOT NULL,
    query_end TEXT NOT NULL,
    last_successful_boundary TEXT,
    last_request_id TEXT,
    last_completed_at TEXT,
    PRIMARY KEY (client_rfc, service, direction)
)
"""

_CREATE_SOURCE_RECORDS = """
CREATE TABLE IF NOT EXISTS source_records (
    uuid TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL
)
"""

_UPSERT_JOB = """
INSERT INTO download_jobs (
    job_id, client_rfc, service, direction, request_id, query_start, query_end,
    policy_version, status, created_at, completed_at, pipeline_run_id
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (job_id) DO UPDATE SET
    client_rfc = excluded.client_rfc,
    service = excluded.service,
    direction = excluded.direction,
    request_id = excluded.request_id,
    query_start = excluded.query_start,
    query_end = excluded.query_end,
    policy_version = excluded.policy_version,
    status = excluded.status,
    created_at = excluded.created_at,
    completed_at = excluded.completed_at,
    pipeline_run_id = excluded.pipeline_run_id
"""

_SELECT_JOB = """
SELECT
    job_id, client_rfc, service, direction, request_id, query_start, query_end,
    policy_version, status, created_at, completed_at, pipeline_run_id
FROM download_jobs
WHERE job_id = ?
"""

_UPSERT_CURSOR = """
INSERT INTO download_cursors (
    client_rfc, service, direction, query_start, query_end,
    last_successful_boundary, last_request_id, last_completed_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (client_rfc, service, direction) DO UPDATE SET
    query_start = excluded.query_start,
    query_end = excluded.query_end,
    last_successful_boundary = excluded.last_successful_boundary,
    last_request_id = excluded.last_request_id,
    last_completed_at = excluded.last_completed_at
"""

_SELECT_CURSOR = """
SELECT
    client_rfc, service, direction, query_start, query_end,
    last_successful_boundary, last_request_id, last_completed_at
FROM download_cursors
WHERE client_rfc = ? AND service = ? AND direction = ?
"""

_INSERT_SOURCE = """
INSERT INTO source_records (uuid, sha256) VALUES (?, ?)
"""

_SELECT_SOURCE = """
SELECT uuid, sha256 FROM source_records WHERE uuid = ?
"""

_CREATE_DOCUMENTS = """
CREATE TABLE IF NOT EXISTS documents (
    contributor_rfc TEXT NOT NULL,
    uuid TEXT NOT NULL,
    perspective TEXT NOT NULL,
    tipo TEXT NOT NULL,
    version TEXT NOT NULL,
    moneda TEXT,
    emisor_rfc TEXT NOT NULL,
    receptor_rfc TEXT,
    source_hash TEXT NOT NULL,
    fecha TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_run_id TEXT,
    PRIMARY KEY (contributor_rfc, uuid)
)
"""

#: A document is identified by **whose book it lands in plus its UUID** (§4/§7). One CFDI
#: legitimately appears twice — as a recibido under the receiver and as an emitido under the
#: issuer — so ``uuid`` alone is not an identity, and the index keeps the by-uuid question a
#: lookup rather than a scan.
_CREATE_DOCUMENTS_BY_UUID = "CREATE INDEX IF NOT EXISTS documents_by_uuid ON documents (uuid)"

_CREATE_FISCAL_EVENTS = """
CREATE TABLE IF NOT EXISTS fiscal_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid TEXT NOT NULL,
    contributor_rfc TEXT NOT NULL,
    kind TEXT NOT NULL,
    effective_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    detail_json TEXT,
    UNIQUE (uuid, contributor_rfc, kind, effective_at, source_hash)
)
"""

_CREATE_CONTRIBUTOR_PROFILES = """
CREATE TABLE IF NOT EXISTS contributor_profiles (
    client_rfc TEXT NOT NULL,
    profile_version INTEGER NOT NULL,
    nombre TEXT NOT NULL,
    persona_tipo TEXT NOT NULL,
    regimen_fiscal_code TEXT NOT NULL,
    regimen_fiscal_description TEXT NOT NULL,
    situacion_fiscal TEXT NOT NULL,
    fecha_inicio_operaciones TEXT,
    codigo_postal TEXT,
    csf_hash TEXT NOT NULL,
    csf_obtained_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (client_rfc, profile_version)
)
"""

#: The obligation list is a child table of a profile version, not a JSON/TEXT blob:
#: §7a's profile is versioned and immutable, so its items must be readable as rows and
#: must keep their source order — `ordinal` is that order, and (client_rfc,
#: profile_version, ordinal) is the key. The parent link is a recorded key verified by
#: the test suite; SQLite foreign keys are not enforced anywhere in this repository.
_CREATE_PROFILE_OBLIGACIONES = """
CREATE TABLE IF NOT EXISTS profile_obligaciones (
    client_rfc TEXT NOT NULL,
    profile_version INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    code TEXT NOT NULL,
    description TEXT NOT NULL,
    PRIMARY KEY (client_rfc, profile_version, ordinal)
)
"""

_CREATE_CSF_ARTIFACTS = """
CREATE TABLE IF NOT EXISTS csf_artifacts (
    sha256 TEXT PRIMARY KEY,
    stored_path TEXT NOT NULL,
    recorded_at TEXT NOT NULL
)
"""

_CREATE_REVIEW_FLAGS = """
CREATE TABLE IF NOT EXISTS review_flags (
    flag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_kind TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    flag_type TEXT NOT NULL,
    reason TEXT NOT NULL,
    state TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    closes_flag_id INTEGER REFERENCES review_flags (flag_id),
    UNIQUE (closes_flag_id)
)
"""

_CREATE_PIPELINE_RUNS = """
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id TEXT PRIMARY KEY,
    flow TEXT NOT NULL,
    client_rfc TEXT NOT NULL,
    period TEXT,
    status TEXT NOT NULL,
    failed_stage TEXT,
    per_stage_json TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT
)
"""

# --- M3 accounting facts (§11 M3) ---------------------------------------------------
#: §6's metadata observation — what was read, when, and the hash that proves it.
#: ``status`` carries the fiscal vocabulary (``Vigente``/``Cancelado``); the SAT query's
#: internal codes never reach this table (D-M3-7b). ``cancellation_date`` is the
#: cancellation's effective date, which is also when it enters the journal
#: (§8a/payroll-withholding-drafts).
_CREATE_METADATA_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS metadata_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid TEXT NOT NULL,
    contributor_rfc TEXT NOT NULL,
    status TEXT NOT NULL,
    cancellation_date TEXT,
    cancellation_reason TEXT,
    substitution_uuid TEXT,
    retrieved_at TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    UNIQUE (uuid, contributor_rfc, retrieved_at, source_hash)
)
"""

#: One journal entry per (contributor, source, rule, rule_version, mapping_version):
#: ``entry_key`` is the §8/idempotency-fingerprint fingerprint, and the fields it was built from are
#: stored
#: beside it so the row stays auditable without decoding the key. ``posting_state`` is
#: one of the three words of §8/posting-state-vs-review-state and is never updated (see the guards
#: below). No
#: ``perspective`` column: §8/idempotency-fingerprint encodes EMITIDO/RECIBIDO in the rule id.
#: ``source_uuid``
#: is NOT NULL because an entry without it has no fingerprint to be keyed by — the
#: missing-identity case is a review flag on the document, never a keyless entry
#: (§8/posting-eligibility-gate).
#: ``assumptions`` is the §8/assumed-pue evidence a rule presumed, as a JSON array of the stable
#: ``AccountingAssumption`` words — evidence *about* the entry, never part of its key or a
#: leg's (§8/idempotency-fingerprint), which is why no fingerprint depends on it. It is NOT NULL
#: DEFAULT '[]'
#: because ``[]`` is the domain's own value for "presumed nothing", so an unassumed entry
#: needs no special case; a writer that omits the column is indistinguishable from a rule
#: that presumed nothing, so the journal writer must state its assumptions explicitly.
#: A later promotion (§8/assumed-pue) is a new record: the table is append-only.
_CREATE_JOURNAL_ENTRIES = """
CREATE TABLE IF NOT EXISTS journal_entries (
    entry_key TEXT PRIMARY KEY,
    contributor_rfc TEXT NOT NULL,
    source_uuid TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    mapping_version TEXT NOT NULL,
    posting_state TEXT NOT NULL,
    entry_date TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    assumptions TEXT NOT NULL DEFAULT '[]'
)
"""

#: One leg per row: ``(entry_key, line_key)`` identifies it (§8/idempotency-fingerprint) and
#: ``ordinal``
#: records the order the rule proposed. ``amount`` is TEXT — money is Decimal end to end
#: and never REAL (§4). An entry may have zero legs (§8a/payroll-withholding-drafts's 4.10/4.13
#: drafts), so
#: nothing requires a leg. The parent link is a recorded key verified by the test suite;
#: SQLite foreign keys are not enforced anywhere in this repository (M2-E convention).
#: ``account_role`` is the semantic role the rule named and ``resolved_account`` the
#: concrete account the client's mapping resolved it to *at posting time* (§8a/mapping-config), so a
#: POSTED leg never depends on today's YAML. It is nullable because ``None`` is the
#: resolution of a leg nothing was posted to: a refused entry's unmapped role is a
#: ``PROPOSED`` audit row, and a skip has no legs at all (§8/skipped-vs-needs-review). A POSTED
#: aggregate that
#: left a leg unresolved is refused by ``JournalEntryStore``'s shared contract, never
#: stored — the column's nullability is about *non-posted* rows, not about POSTED ones.
_CREATE_JOURNAL_LINES = """
CREATE TABLE IF NOT EXISTS journal_lines (
    entry_key TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    line_key TEXT NOT NULL,
    account_role TEXT NOT NULL,
    side TEXT NOT NULL,
    amount TEXT NOT NULL,
    resolved_account TEXT,
    PRIMARY KEY (entry_key, line_key),
    UNIQUE (entry_key, ordinal)
)
"""

#: The evidence of one posting, written with the entry: the extracted XML hash plus the
#: rule/policy/mapping versions that produced it, so the posting can be explained later
#: without re-reading the source. The FX columns are filled only when a conversion was
#: needed (§8/rep-4-5); the rate is TEXT like every other amount.
_CREATE_POSTING_SNAPSHOT = """
CREATE TABLE IF NOT EXISTS posting_snapshot (
    entry_key TEXT PRIMARY KEY,
    source_hash TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    mapping_version TEXT NOT NULL,
    posted_at TEXT NOT NULL,
    valuation_date TEXT,
    valuation_source TEXT,
    valuation_rate TEXT
)
"""

_M3_FACT_TABLES: tuple[str, ...] = (
    _CREATE_METADATA_SNAPSHOTS,
    _CREATE_JOURNAL_ENTRIES,
    _CREATE_JOURNAL_LINES,
    _CREATE_POSTING_SNAPSHOT,
)

#: The only database-level enforcement in this repository: an accounting fact is written
#: once (§8/posting-state-vs-review-state). UPDATE and DELETE abort, so a rewritten posting state or
#: a silently
#: re-amounted leg is not merely forbidden by convention — SQLite refuses it. Guard names
#: are derived from the table, and ``IF NOT EXISTS`` keeps re-running ``init_schema`` on an
#: existing database a no-op.
_APPEND_ONLY_TABLES: tuple[str, ...] = (
    "metadata_snapshots",
    "journal_entries",
    "journal_lines",
    "posting_snapshot",
)


def _append_only_guards(table: str) -> tuple[str, str]:
    """The two triggers that freeze ``table``, named after it so the guard is traceable."""
    return (
        f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_update
BEFORE UPDATE ON {table}
BEGIN
    SELECT RAISE(ABORT, '{table} is append-only: a fact is written once (§8)');
END
""",
        f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_delete
BEFORE DELETE ON {table}
BEGIN
    SELECT RAISE(ABORT, '{table} is append-only: a fact is never erased (§8)');
END
""",
    )


_APPEND_ONLY_GUARDS: tuple[str, ...] = tuple(
    statement for table in _APPEND_ONLY_TABLES for statement in _append_only_guards(table)
)

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (_CREATE_DOWNLOAD_JOBS, _CREATE_DOWNLOAD_CURSORS, _CREATE_SOURCE_RECORDS),
    2: (
        _CREATE_DOCUMENTS,
        _CREATE_FISCAL_EVENTS,
        _CREATE_CONTRIBUTOR_PROFILES,
        _CREATE_CSF_ARTIFACTS,
        _CREATE_REVIEW_FLAGS,
        _CREATE_PIPELINE_RUNS,
    ),
    3: (_CREATE_PROFILE_OBLIGACIONES,),
    4: (*_M3_FACT_TABLES, *_APPEND_ONLY_GUARDS),
    # A column, not a table: ``CREATE TABLE IF NOT EXISTS`` cannot add one to the table
    # step 4 already created, and an unconditional ALTER here would collide with the
    # column a fresh database was just built with. ``_ensure_entry_assumptions`` does
    # the work, idempotently, so this step carries no statements.
    5: (),
    # The same shape as v5, for the same reason: ``journal_lines`` exists since step 4,
    # so the posting-time account is an additive column, not a statement this ladder can
    # carry. ``_ensure_line_resolved_account`` adds it, idempotently.
    6: (),
    # The same shape as v5/v6, for a different reason: the v7 change is ``documents``'
    # *primary key*, and a key is not something ``CREATE TABLE IF NOT EXISTS`` can alter
    # on a table that already exists. The shape lives in step 2's statement, which now
    # creates the composite key — a database built before v7 must be deleted, not
    # migrated (see ``SCHEMA_VERSION``). This version number exists so a file's age is
    # still recorded, and carries no statements.
    7: (),
    # v8 adds ``documents.fecha`` — the CFDI's own header date, which §11 M4's workbook
    # selects a period by. An additive column cannot be a statement this ladder carries
    # (``CREATE TABLE IF NOT EXISTS`` cannot alter an existing table), so this step is
    # empty and ``_ensure_document_fecha`` adds it, idempotently. **Rows written before
    # v8 cannot be dated**, and nothing here can recover their month: such a file is
    # refused on open (``_refuse_undated_documents``) rather than migrated, because
    # migrating would advertise empty periods instead of an unreadable database.
    8: (),
}

_DOCUMENT_COLUMNS = """
    uuid, contributor_rfc, perspective, tipo, version, moneda, emisor_rfc,
    receptor_rfc, source_hash, fecha, first_seen_at, last_seen_at, last_run_id
"""

_INSERT_DOCUMENT = f"""
INSERT INTO documents ({_DOCUMENT_COLUMNS})
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_SELECT_DOCUMENT = f"""
SELECT {_DOCUMENT_COLUMNS} FROM documents WHERE contributor_rfc = ? AND uuid = ?
"""

_UPDATE_DOCUMENT_PROJECTION = """
UPDATE documents SET last_seen_at = ?, last_run_id = ? WHERE contributor_rfc = ? AND uuid = ?
"""

_EVENT_COLUMNS = """
    uuid, contributor_rfc, kind, effective_at, recorded_at, source_hash, detail_json
"""

_INSERT_EVENT = f"""
INSERT INTO fiscal_events ({_EVENT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT DO NOTHING
"""

_SELECT_EVENTS = f"""
SELECT {_EVENT_COLUMNS} FROM fiscal_events WHERE uuid = ? ORDER BY event_id
"""

#: The stored vocabulary of ``status`` is the received fiscal word
#: (§8a/metadata-snapshot-representation/D-M3-7b), never the
#: SAT query's internal codes; the mapping lives only in this adapter, so no word reaches the
#: domain. ``_status_word``/``_status_from_word`` fall back to the enum's own value / ``UNKNOWN``
#: exactly as §8a/metadata-snapshot-representation prescribes ("anything else/absent → UNKNOWN;
#: never crash, never guess").
_STATUS_FROM_WORD: dict[str, FiscalDocumentStatus] = {
    "Vigente": FiscalDocumentStatus.VIGENTE,
    "Cancelado": FiscalDocumentStatus.CANCELLED,
}
_STATUS_WORD: dict[FiscalDocumentStatus, str] = {
    status: word for word, status in _STATUS_FROM_WORD.items()
}

_METADATA_COLUMNS = """
    uuid, contributor_rfc, status, cancellation_date, cancellation_reason,
    substitution_uuid, retrieved_at, source_hash
"""

#: ``ON CONFLICT DO NOTHING`` mirrors ``_INSERT_EVENT``: identical evidence is a no-op while a
#: differently-shaped observation (a new ``retrieved_at`` or hash) inserts, so a refresh appends.
_INSERT_METADATA = f"""
INSERT INTO metadata_snapshots ({_METADATA_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT DO NOTHING
"""

#: Newest by ``retrieved_at``; a ``retrieved_at`` tie is broken by insertion order
#: (``snapshot_id DESC``) so a later observation wins — the same rule the memory adapter uses.
_SELECT_LATEST_METADATA = f"""
SELECT {_METADATA_COLUMNS} FROM metadata_snapshots
WHERE uuid = ? AND contributor_rfc = ?
ORDER BY retrieved_at DESC, snapshot_id DESC
LIMIT 1
"""

_PROFILE_COLUMNS = """
    client_rfc, profile_version, nombre, persona_tipo, regimen_fiscal_code,
    regimen_fiscal_description, situacion_fiscal, fecha_inicio_operaciones,
    codigo_postal, csf_hash, csf_obtained_at, recorded_at
"""

_INSERT_PROFILE = f"""
INSERT INTO contributor_profiles ({_PROFILE_COLUMNS})
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_SELECT_PROFILE = f"""
SELECT {_PROFILE_COLUMNS} FROM contributor_profiles
WHERE client_rfc = ? AND profile_version = ?
"""

_SELECT_LATEST_PROFILE = f"""
SELECT {_PROFILE_COLUMNS} FROM contributor_profiles
WHERE client_rfc = ? ORDER BY profile_version DESC LIMIT 1
"""

_INSERT_OBLIGACION = """
INSERT INTO profile_obligaciones (client_rfc, profile_version, ordinal, code, description)
VALUES (?, ?, ?, ?, ?)
"""

_SELECT_OBLIGACIONES = """
SELECT code, description FROM profile_obligaciones
WHERE client_rfc = ? AND profile_version = ? ORDER BY ordinal
"""

_INSERT_CSF_ARTIFACT = """
INSERT INTO csf_artifacts (sha256, stored_path, recorded_at) VALUES (?, ?, ?)
"""

_SELECT_CSF_ARTIFACT = """
SELECT sha256, stored_path, recorded_at FROM csf_artifacts WHERE sha256 = ?
"""

_FLAG_COLUMNS = """
    flag_id, subject_kind, subject_id, flag_type, reason, state, occurred_at,
    closes_flag_id
"""

_INSERT_FLAG = """
INSERT INTO review_flags (
    subject_kind, subject_id, flag_type, reason, state, occurred_at, closes_flag_id
) VALUES (?, ?, ?, ?, ?, ?, ?)
"""

_SELECT_FLAG = f"""
SELECT {_FLAG_COLUMNS} FROM review_flags WHERE flag_id = ?
"""

_SELECT_FLAGS = f"""
SELECT {_FLAG_COLUMNS} FROM review_flags
WHERE subject_kind = ? AND subject_id = ? ORDER BY flag_id
"""

_SELECT_FLAG_CLOSURE = f"""
SELECT {_FLAG_COLUMNS} FROM review_flags WHERE closes_flag_id = ?
"""

_SELECT_OPEN_FLAGS = f"""
SELECT {_FLAG_COLUMNS} FROM review_flags
WHERE subject_kind = ? AND subject_id = ? AND closes_flag_id IS NULL
  AND flag_id NOT IN (SELECT closes_flag_id FROM review_flags WHERE closes_flag_id IS NOT NULL)
ORDER BY flag_id
"""

_RUN_COLUMNS = """
    run_id, flow, client_rfc, period, status, failed_stage, per_stage_json,
    started_at, finished_at
"""

_UPSERT_RUN = f"""
INSERT INTO pipeline_runs ({_RUN_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (run_id) DO UPDATE SET
    flow = excluded.flow,
    client_rfc = excluded.client_rfc,
    period = excluded.period,
    status = excluded.status,
    failed_stage = excluded.failed_stage,
    per_stage_json = excluded.per_stage_json,
    started_at = excluded.started_at,
    finished_at = excluded.finished_at
"""

_SELECT_RUN = f"""
SELECT {_RUN_COLUMNS} FROM pipeline_runs WHERE run_id = ?
"""

_SELECT_RUNS_FOR_CLIENT = f"""
SELECT {_RUN_COLUMNS} FROM pipeline_runs WHERE client_rfc = ? ORDER BY started_at, run_id
"""

#: `journal_entries` and `posting_snapshot` are two halves of one recorded fact — the entry
#: and the evidence written beside it (§8/posting-eligibility-gate) — so a read joins them instead
#: of trusting the
#: entry row on its own. ``policy_version`` lives only in the snapshot (it is evidence about
#: the posting, not part of its identity), which is what makes the join mandatory rather than
#: a convenience. ``LEFT JOIN`` so a half-written posting is *seen* and refused, never
#: silently read as "no such entry".
_JOURNAL_ENTRY_COLUMNS = """
    e.entry_key, e.contributor_rfc, e.source_uuid, e.source_hash, e.rule_id, e.rule_version,
    e.mapping_version, e.posting_state, e.entry_date, e.recorded_at, e.assumptions,
    s.policy_version, s.valuation_date, s.valuation_source, s.valuation_rate
"""

_SELECT_JOURNAL_ENTRY = f"""
SELECT {_JOURNAL_ENTRY_COLUMNS}
FROM journal_entries AS e LEFT JOIN posting_snapshot AS s ON s.entry_key = e.entry_key
WHERE e.entry_key = ?
"""

_SELECT_JOURNAL_ENTRIES_FOR_SOURCE = f"""
SELECT {_JOURNAL_ENTRY_COLUMNS}
FROM journal_entries AS e LEFT JOIN posting_snapshot AS s ON s.entry_key = e.entry_key
WHERE e.contributor_rfc = ? AND e.source_uuid = ?
ORDER BY e.recorded_at, e.entry_key
"""

_SELECT_JOURNAL_LINES = """
SELECT line_key, ordinal, account_role, side, amount, resolved_account
FROM journal_lines WHERE entry_key = ? ORDER BY ordinal
"""

_INSERT_JOURNAL_ENTRY = """
INSERT INTO journal_entries (
    entry_key, contributor_rfc, source_uuid, source_hash, rule_id, rule_version,
    mapping_version, posting_state, entry_date, recorded_at, assumptions
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_INSERT_JOURNAL_LINE = """
INSERT INTO journal_lines (
    entry_key, ordinal, line_key, account_role, side, amount, resolved_account
) VALUES (?, ?, ?, ?, ?, ?, ?)
"""

#: §8a/fx-valuation-evidence's valuation evidence is written only when a conversion happened: the
#: three columns
#: are NULL for an `MXN` posting, and a reader can therefore tell "valued at this rate" from
#: "needed no valuation" without re-reading the source document.
_INSERT_POSTING_SNAPSHOT = """
INSERT INTO posting_snapshot (
    entry_key, source_hash, rule_version, policy_version, mapping_version, posted_at,
    valuation_date, valuation_source, valuation_rate
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _iso(value: datetime) -> str:
    """Serialize as tz-aware UTC (naive treated as UTC; aware converted to UTC)."""
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=UTC)
    else:
        value = value.astimezone(UTC)
    return value.isoformat()


def _from_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _utc(value: datetime) -> datetime:
    """Normalize to tz-aware UTC (naive treated as UTC) — the same rule as _iso."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _ensure_run_link(conn: sqlite3.Connection) -> None:
    """Add `download_jobs.pipeline_run_id` to a database created before M2 (§7).

    M1 databases have no ``user_version``, so a plain CREATE TABLE would leave an
    existing `download_jobs` without the run link; this is the one additive ALTER
    of the ladder. Guarded by a column check (and skipped when the table is not
    there yet), so it is idempotent.
    """
    columns = _columns(conn, "download_jobs")
    if columns and "pipeline_run_id" not in columns:
        conn.execute("ALTER TABLE download_jobs ADD COLUMN pipeline_run_id TEXT")


def _ensure_document_fecha(conn: sqlite3.Connection) -> None:
    """Add ``documents.fecha`` — the CFDI header date — to a database created before v8.

    Additive and idempotent, the same shape as the run link: guarded by a column check and
    skipped when the table is not there yet. The column is nullable because a document may state
    no parsable ``Fecha``; rows written before v8 keep it NULL, which is why an *empty* old file
    may be migrated and a *populated* one is refused (``_refuse_undated_documents``).
    """
    columns = _columns(conn, "documents")
    if columns and "fecha" not in columns:
        conn.execute("ALTER TABLE documents ADD COLUMN fecha TEXT")


def _ensure_profile_postal_code(conn: sqlite3.Connection) -> None:
    """Add `contributor_profiles.codigo_postal` to a schema-2 database (M2-E).

    The v3 step is the child table; the postal code is a new column on a table that
    already exists, so it is added by the same guarded, additive ALTER shape M2 used
    for the run link. Existing rows read as ``NULL``, which is exactly "the constancia
    did not state a postal code" — nothing is backfilled or invented.
    """
    columns = _columns(conn, "contributor_profiles")
    if columns and "codigo_postal" not in columns:
        conn.execute("ALTER TABLE contributor_profiles ADD COLUMN codigo_postal TEXT")


def _ensure_entry_assumptions(conn: sqlite3.Connection) -> None:
    """Add `journal_entries.assumptions` to a schema-4 database (M3, §8/assumed-pue).

    The v4 step created the table; v5 adds a column to a table that already exists, so
    this is the same guarded, additive ALTER shape M2 and M2-E used. No table, no-op;
    column already present, no-op — which also covers the fresh database, whose table
    step 4 just built with the column.

    A pre-v5 row reads as ``'[]'``, and that is exactly true of it: no application
    journal writer existed before v5 (``journal_entries`` has no repository and no
    port), so no stored row lost an assumption, and ``[]`` is the domain's own value
    for "presumed nothing" (``ProposedJournalEntry.assumptions``). Nothing is
    backfilled or invented.
    """
    columns = _columns(conn, "journal_entries")
    if columns and "assumptions" not in columns:
        conn.execute(
            "ALTER TABLE journal_entries ADD COLUMN assumptions TEXT NOT NULL DEFAULT '[]'"
        )


def _ensure_line_resolved_account(conn: sqlite3.Connection) -> None:
    """Add `journal_lines.resolved_account` to a schema-5 database (M3, §8a/mapping-config).

    The v4 step created the table and v6 adds a column to it, so this is the same
    guarded, additive ALTER shape v5 used for the entry's assumptions. No table, no-op;
    column already present, no-op — which also covers the fresh database, whose table
    step 4 just built with the column.

    It is deliberately *nullable and without a default*: the column records what the
    mapping resolved a leg to **when it was posted**, and only a POSTED leg has such a
    fact. A pre-v6 row had no such fact — no journal writer existed before v6, and a
    non-posted leg resolves nothing — so ``NULL`` ("not recorded") is the truthful
    value, never a backfilled or invented account. The POSTED-needs-an-account rule is
    the writer's shared invariant (``JournalEntryRecord``), not a table default, because
    SQLite cannot express "required *when* ``posting_state = 'posted'``" without a
    trigger — and a trigger would freeze the column against the very ALTERs the ladder
    depends on.
    """
    columns = _columns(conn, "journal_lines")
    if columns and "resolved_account" not in columns:
        conn.execute("ALTER TABLE journal_lines ADD COLUMN resolved_account TEXT")


def init_schema(conn: sqlite3.Connection) -> None:
    """Create/migrate the SQLite schema up to :data:`SCHEMA_VERSION` (§11).

    Authoritative entry point for the application: applies every missing
    migration step in order (``CREATE TABLE IF NOT EXISTS`` plus the guarded
    additive ``ALTER``s the ladder cannot express as statements), then advances
    ``PRAGMA user_version``. Idempotent, and never drops, recreates or rewrites
    existing rows — including rows written by a pre-M2 database. A database
    already stamped with a *newer* version is left at that version (never lowered).

    **A database from before the composite key is refused, not relabelled.** ``documents``
    became ``PRIMARY KEY (contributor_rfc, uuid)`` in v7, and ``CREATE TABLE IF NOT EXISTS``
    cannot change a table that already exists: the old table would stay keyed by ``uuid`` alone
    while this function stamped ``user_version = 7`` on it, and the first read would fail as
    ``no such column: contributor_rfc`` — an error about a column, a long way from its cause.
    So the shape is checked *first* and the file is refused with a
    :data:`~sat_descarga_masiva.application.setup.SetupProblem.STALE_DATABASE`, whose fix is a
    reset (the file is development data; the evidence lives on disk beside it).

    **A populated database from before v8 is refused for the same reason in a different shape.**
    ``documents.fecha`` is what selects a document's period, and rows written before it existed
    cannot be dated: migrating them would make every old month read as *empty* — a silently wrong
    report instead of an unreadable file. An empty file of the same age migrates normally, since
    there is no row to mis-date.
    """
    conn.row_factory = sqlite3.Row
    _refuse_legacy_documents(conn)
    version = _user_version(conn)
    _refuse_undated_documents(conn, version)
    for step in range(version + 1, SCHEMA_VERSION + 1):
        for statement in _MIGRATIONS[step]:
            conn.execute(statement)
    _ensure_run_link(conn)
    _ensure_profile_postal_code(conn)
    _ensure_entry_assumptions(conn)
    _ensure_line_resolved_account(conn)
    _ensure_document_fecha(conn)
    if version < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def _refuse_legacy_documents(conn: sqlite3.Connection) -> None:
    """Refuse a ``documents`` table the composite key cannot use (``SetupError``)."""
    if not _table_exists(conn, "documents"):
        return
    if "contributor_rfc" in _columns(conn, "documents"):
        return
    raise SetupError(
        "esta base de datos es de una versión anterior: los documentos se identificaban solo por"
        " su UUID. Elimine el archivo de la base de datos (o use --reset) y vuelva a ejecutar.",
        problem=SetupProblem.STALE_DATABASE,
        detail="documents.contributor_rfc is missing: the file predates schema v7",
    )


def _refuse_undated_documents(conn: sqlite3.Connection, version: int) -> None:
    """Refuse a populated database whose document rows cannot be dated (``SetupError``).

    A file written before schema v8 has no ``documents.fecha``, and no code here can recover a
    document's month from the row: the date is in the evidence, not in the projection. Adding
    the column would succeed — and every old document would then claim no period, so §11 M4's
    workbook would print an empty month as though there had been nothing to report. A wrong
    answer is worse than a loud stop, so the file is refused: the database is disposable
    development data and the evidence is on disk beside it, which makes the fix a reset.

    An *empty* file of the same age is migrated normally: there is no row to mis-date.
    """
    if version >= SCHEMA_VERSION or not _table_exists(conn, "documents"):
        return
    if "fecha" in _columns(conn, "documents"):
        return
    if not int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]):
        return
    raise SetupError(
        "esta base de datos es de una versión anterior: sus documentos no guardan la fecha de"
        " su período, así que los reportes los verían fuera de todo mes. Elimine el archivo de"
        " la base de datos y vuelva a ejecutar (la evidencia sigue en disco).",
        problem=SetupProblem.STALE_DATABASE,
        detail=(
            "documents.fecha is missing and the file has document rows: cannot date them"
            f" (schema {version} < {SCHEMA_VERSION})"
        ),
    )


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def upgrade_run_identities(conn: sqlite3.Connection) -> int:
    """Re-key pre-taxpayer run ids to the taxpayer each row itself names (§7).

    Before M7 a Process run's id was ``process-YYYY-MM`` — the month and nothing else — so
    two clients processing one period shared a primary key and the second client's upsert
    overwrote the first client's run row. The fix is the id
    (:func:`~sat_descarga_masiva.domain.model.pipeline_run.process_run_id`), which leaves
    every database recorded under the old shape needing the same correction applied to its
    values. No column, table or index changes: this rewrite is why the schema version stays
    where it is.

    Three passes, and each one follows the same rule: **the taxpayer comes from the row
    that holds the id**, never from a surviving run. A run row names its own client and
    period; a document names the ``contributor_rfc`` whose stage last saw it; a job names
    its ``client_rfc``. Those columns were written by the writer that also wrote the id, so
    reading the owner back out of them is re-reading a recorded fact, not guessing one.

    What this deliberately does *not* do:

    - It never re-points a dependent reference at another taxpayer's run. When the old
      overwrite bug already destroyed a run row, that taxpayer's documents and jobs keep
      citing ``process-{their RFC}-{month}`` — a run this database no longer has. A
      dangling reference to the right taxpayer is the honest outcome; attributing the row
      to the survivor would be a lie, and inventing the lost History row is forbidden.
    - It never touches an id it cannot verify: a non-legacy id is left alone, and so is a
      legacy id whose month disagrees with the row's own ``period`` column (an internally
      inconsistent row is preserved verbatim rather than re-dated), or an id whose owner
      column does not hold a valid RFC.
    - It never clobbers: if the taxpayer-scoped id is already present — a row recorded after
      the fix — the legacy row is left as it stands rather than colliding with it.

    Accounting is untouched by construction: no accounting table carries a run id, and an
    ``entry_key`` is derived from the document and the rule, so no posting moves and no
    idempotency key changes.

    Idempotent (a second call finds no legacy id left) and all-or-nothing (one ``BEGIN
    IMMEDIATE``; any failure rolls the whole rewrite back). Returns the number of rows it
    re-keyed, across the three tables.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        changed = _rekey_runs(conn) + _rekey_documents(conn) + _rekey_download_jobs(conn)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return changed


def _taxpayer_scoped_run_id(legacy_id: str, owner: str) -> str | None:
    """The taxpayer-scoped form of ``legacy_id``, or ``None`` when it cannot be attributed.

    The month is the only thing a legacy id states, so it comes from the id. The owner
    comes from the row holding that id. ``None`` means "leave this id alone": either it is
    not a legacy Process id at all, or its owner column holds something that is not an RFC —
    in which case this database cannot name a taxpayer and must not invent one.
    """
    month = legacy_process_run_period(legacy_id)
    if month is None:
        return None
    try:
        return process_run_id(Rfc(owner), month)
    except ValueError:
        return None


def _rekey_runs(conn: sqlite3.Connection) -> int:
    """`pipeline_runs.run_id`, when the row's own ``period`` confirms the id's month."""
    rows = conn.execute(
        "SELECT run_id, client_rfc, period FROM pipeline_runs WHERE flow = ?",
        (PipelineFlow.PROCESS.value,),
    ).fetchall()
    taken = {row["run_id"] for row in conn.execute("SELECT run_id FROM pipeline_runs")}
    changed = 0
    for row in rows:
        month = legacy_process_run_period(row["run_id"])
        if month is None or row["period"] != month:
            continue
        new_id = _taxpayer_scoped_run_id(row["run_id"], row["client_rfc"])
        if new_id is None or new_id in taken:
            continue
        conn.execute(
            "UPDATE pipeline_runs SET run_id = ? WHERE run_id = ?", (new_id, row["run_id"])
        )
        taken.discard(row["run_id"])
        taken.add(new_id)
        changed += 1
    return changed


def _rekey_documents(conn: sqlite3.Connection) -> int:
    """`documents.last_run_id`, owner = the document's own ``contributor_rfc``."""
    rows = conn.execute(
        "SELECT uuid, contributor_rfc, last_run_id FROM documents WHERE last_run_id IS NOT NULL"
    ).fetchall()
    changed = 0
    for row in rows:
        new_id = _taxpayer_scoped_run_id(row["last_run_id"], row["contributor_rfc"])
        if new_id is None:
            continue
        conn.execute(
            "UPDATE documents SET last_run_id = ? WHERE contributor_rfc = ? AND uuid = ?",
            (new_id, row["contributor_rfc"], row["uuid"]),
        )
        changed += 1
    return changed


def _rekey_download_jobs(conn: sqlite3.Connection) -> int:
    """`download_jobs.pipeline_run_id`, owner = the job's own ``client_rfc``."""
    rows = conn.execute(
        "SELECT job_id, client_rfc, pipeline_run_id FROM download_jobs"
        " WHERE pipeline_run_id IS NOT NULL"
    ).fetchall()
    changed = 0
    for row in rows:
        new_id = _taxpayer_scoped_run_id(row["pipeline_run_id"], row["client_rfc"])
        if new_id is None:
            continue
        conn.execute(
            "UPDATE download_jobs SET pipeline_run_id = ? WHERE job_id = ?",
            (new_id, row["job_id"]),
        )
        changed += 1
    return changed


def open_database(path: Path) -> sqlite3.Connection:
    """Open (or create) an installation database, at the current schema version.

    The one thing this module cannot do for itself: a caller has to say *which file*.
    Every adapter takes a connection and ``init_schema`` migrates it, so the pair lives
    here where the schema contract lives, and the choice of path stays in composition.

    ``isolation_level=None`` is ``SqliteUnitOfWork``'s requirement, not a preference: the
    driver must not open a transaction behind the unit's back, because then ``BEGIN
    IMMEDIATE`` would raise and the unit's COMMIT would end a transaction it did not
    begin. ``check_same_thread=False`` is required because the Process flow runs on a
    worker thread — and it is exactly why composition hands one ``RLock`` to both the
    unit of work and the screens' History read: on a shared connection a reader is a
    participant in the writer's transaction, so the lock, not the driver's per-statement
    serialization, is what keeps a half-written document out of a read.

    It also brings a recorded *value* current: ``upgrade_run_identities`` re-keys the run
    ids a pre-M7 build wrote (``process-YYYY-MM``, no taxpayer) to the taxpayer each row
    names, so opening an installation is the one moment a legacy file is corrected — before
    any screen reads it and before anything writes a new id. It changes no structure, so
    ``PRAGMA user_version`` still says :data:`SCHEMA_VERSION` either way.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    init_schema(conn)
    # The values a recorded run answers to are part of opening a database, not part of its
    # structure: ``upgrade_run_identities`` re-keys ids written before a Process run named
    # its taxpayer, and changes nothing else. It stays out of ``init_schema`` so that
    # "migration" keeps meaning "structure" — and so a schema version still says exactly
    # which tables and columns a file has.
    upgrade_run_identities(conn)
    return conn


def _job_from_row(row: sqlite3.Row) -> DownloadJob:
    return DownloadJob(
        job_id=row["job_id"],
        client_rfc=Rfc(row["client_rfc"]),
        service=ServiceType(row["service"]),
        direction=Direction(row["direction"]),
        request_id=RequestId(row["request_id"]),
        query_start=_from_iso(row["query_start"]),
        query_end=_from_iso(row["query_end"]),
        policy_version=row["policy_version"],
        status=JobStatus(row["status"]),
        created_at=_from_iso(row["created_at"]),
        completed_at=_from_iso(row["completed_at"]) if row["completed_at"] is not None else None,
        pipeline_run_id=row["pipeline_run_id"],
    )


def _cursor_from_row(row: sqlite3.Row) -> DownloadCursor:
    return DownloadCursor(
        client_rfc=Rfc(row["client_rfc"]),
        service=ServiceType(row["service"]),
        direction=Direction(row["direction"]),
        query_start=_from_iso(row["query_start"]),
        query_end=_from_iso(row["query_end"]),
        last_successful_boundary=_from_iso(row["last_successful_boundary"])
        if row["last_successful_boundary"] is not None
        else None,
        last_request_id=RequestId(row["last_request_id"])
        if row["last_request_id"] is not None
        else None,
        last_completed_at=_from_iso(row["last_completed_at"])
        if row["last_completed_at"] is not None
        else None,
    )


class SqliteDownloadJobRepository:
    """DownloadJobRepository over `download_jobs` (mutable operational state, §11 M1).

    A repeat `save` of the same `job_id` upserts the row in place -- the job's
    operational state is never delete+reinserted, so the row identity stays put.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._conn.execute(_CREATE_DOWNLOAD_JOBS)
        _ensure_run_link(self._conn)  # legacy M1 database: add the M2 run link

    def save(self, job: DownloadJob) -> None:
        self._conn.execute(
            _UPSERT_JOB,
            (
                job.job_id,
                job.client_rfc.value,
                job.service.value,
                job.direction.value,
                job.request_id.value,
                _iso(job.query_start),
                _iso(job.query_end),
                job.policy_version,
                job.status.value,
                _iso(job.created_at),
                _iso(job.completed_at) if job.completed_at is not None else None,
                job.pipeline_run_id,
            ),
        )
        self._conn.commit()

    def get(self, job_id: str) -> DownloadJob | None:
        row = self._conn.execute(_SELECT_JOB, (job_id,)).fetchone()
        return None if row is None else _job_from_row(row)


class SqliteDownloadCursorRepository:
    """DownloadCursorRepository over `download_cursors` (mutable resume state, §11 M1).

    A repeat `save` of the same `(client_rfc, service, direction)` upserts the row in
    place -- the resume marker is never delete+reinserted.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._conn.execute(_CREATE_DOWNLOAD_CURSORS)

    def get(
        self, client_rfc: Rfc, service: ServiceType, direction: Direction
    ) -> DownloadCursor | None:
        row = self._conn.execute(
            _SELECT_CURSOR, (client_rfc.value, service.value, direction.value)
        ).fetchone()
        return None if row is None else _cursor_from_row(row)

    def save(self, cursor: DownloadCursor) -> None:
        self._conn.execute(
            _UPSERT_CURSOR,
            (
                cursor.client_rfc.value,
                cursor.service.value,
                cursor.direction.value,
                _iso(cursor.query_start),
                _iso(cursor.query_end),
                _iso(cursor.last_successful_boundary)
                if cursor.last_successful_boundary is not None
                else None,
                cursor.last_request_id.value if cursor.last_request_id is not None else None,
                _iso(cursor.last_completed_at) if cursor.last_completed_at is not None else None,
            ),
        )
        self._conn.commit()


class SqliteSourceIdentityIndex:
    """UUID -> extracted-XML SHA-256 dedup index (AGENT.md §6).

    This is a *dedup index*, NOT the per-package manifest (that lives in the
    ``source/raw/*.manifest.json`` sidecar, commit 9). The sha256 recorded here
    is the **extracted-XML** digest (the future ``posting_snapshot.source_hash``,
    §5/§11 M3) — distinct from the ZIP hash stored on the manifest sidecar.

    Uniqueness is authoritative in the DB. A UUID with a DIFFERENT sha256 is an
    integrity conflict and raises ``SourceHashConflict`` (caller routes to
    NEEDS_REVIEW); the existing record is NEVER overwritten.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._conn.execute(_CREATE_SOURCE_RECORDS)

    def record(self, identity: SourceIdentity) -> None:
        existing = self._conn.execute(_SELECT_SOURCE, (identity.uuid,)).fetchone()
        if existing is not None:
            if existing["sha256"] == identity.sha256:
                return  # duplicate artifact: idempotent no-op
            raise SourceHashConflict(
                f"source uuid {identity.uuid} already recorded with a different SHA-256"
            )
        self._conn.execute(_INSERT_SOURCE, (identity.uuid, identity.sha256))
        self._conn.commit()

    def get(self, uuid: str) -> SourceIdentity | None:
        row = self._conn.execute(_SELECT_SOURCE, (uuid,)).fetchone()
        return None if row is None else SourceIdentity(uuid=row["uuid"], sha256=row["sha256"])


def _document_from_row(row: sqlite3.Row) -> DocumentRecord:
    return DocumentRecord(
        uuid=Uuid(row["uuid"]),
        contributor_rfc=Rfc(row["contributor_rfc"]),
        perspective=Perspective(row["perspective"]),
        tipo=row["tipo"],
        version=row["version"],
        moneda=row["moneda"],
        emisor_rfc=Rfc(row["emisor_rfc"]),
        receptor_rfc=Rfc(row["receptor_rfc"]) if row["receptor_rfc"] is not None else None,
        source_hash=row["source_hash"],
        fecha=date.fromisoformat(row["fecha"]) if row["fecha"] is not None else None,
        first_seen_at=_from_iso(row["first_seen_at"]),
        last_seen_at=_from_iso(row["last_seen_at"]),
        last_run_id=row["last_run_id"],
    )


def _event_from_row(row: sqlite3.Row) -> FiscalEvent:
    return FiscalEvent(
        uuid=Uuid(row["uuid"]),
        contributor_rfc=Rfc(row["contributor_rfc"]),
        kind=row["kind"],
        effective_at=_from_iso(row["effective_at"]),
        recorded_at=_from_iso(row["recorded_at"]),
        source_hash=row["source_hash"],
        detail_json=row["detail_json"],
    )


def _status_word(status: FiscalDocumentStatus) -> str:
    """Domain enum → the stored fiscal word; an ``UNKNOWN`` observation keeps the enum's value."""
    return _STATUS_WORD.get(status, status.value)


def _status_from_word(word: str) -> FiscalDocumentStatus:
    """The stored fiscal word → domain enum; anything else is ``UNKNOWN``
    (§8a/metadata-snapshot-representation)."""
    return _STATUS_FROM_WORD.get(word, FiscalDocumentStatus.UNKNOWN)


def _metadata_from_row(row: sqlite3.Row) -> MetadataSnapshot:
    return MetadataSnapshot(
        uuid=Uuid(row["uuid"]),
        contributor_rfc=Rfc(row["contributor_rfc"]),
        status=_status_from_word(row["status"]),
        retrieved_at=_from_iso(row["retrieved_at"]),
        source_hash=row["source_hash"],
        cancellation_date=(
            date.fromisoformat(row["cancellation_date"])
            if row["cancellation_date"] is not None
            else None
        ),
        cancellation_reason=row["cancellation_reason"],
        substitution_uuid=(
            Uuid(row["substitution_uuid"]) if row["substitution_uuid"] is not None else None
        ),
    )


def _profile_from_row(
    row: sqlite3.Row, obligaciones: tuple[ObligacionFiscal, ...] = ()
) -> ContributorProfileRecord:
    """Rebuild a profile version from its own columns plus its obligation rows.

    `obligaciones` is passed in rather than read here, so this stays a pure row mapper:
    the child rows are keyed by the same ``(client_rfc, profile_version)`` the caller
    already has in hand. Nothing defaults an absent postal code to a value — ``NULL``
    (the v2 shape, and any constancia that states none) reads back as ``None``.
    """
    raw_date: str | None = row["fecha_inicio_operaciones"]
    return ContributorProfileRecord(
        profile=ContributorProfile(
            rfc=Rfc(row["client_rfc"]),
            nombre=row["nombre"],
            persona_tipo=PersonaTipo(row["persona_tipo"]),
            regimen_fiscal=RegimenFiscal(
                code=row["regimen_fiscal_code"],
                description=row["regimen_fiscal_description"],
            ),
            situacion_fiscal=SituacionFiscal(row["situacion_fiscal"]),
            fecha_inicio_operaciones=date.fromisoformat(raw_date) if raw_date else None,
            obligaciones=obligaciones,
            codigo_postal=row["codigo_postal"],
        ),
        csf_hash=row["csf_hash"],
        csf_obtained_at=_from_iso(row["csf_obtained_at"]),
        profile_version=row["profile_version"],
        recorded_at=_from_iso(row["recorded_at"]),
    )


def _artifact_from_row(row: sqlite3.Row) -> CsfArtifact:
    return CsfArtifact(
        sha256=row["sha256"],
        stored_path=row["stored_path"],
        recorded_at=_from_iso(row["recorded_at"]),
    )


def _flag_from_row(row: sqlite3.Row) -> ReviewFlagRecord:
    return ReviewFlagRecord(
        flag_id=row["flag_id"],
        subject_kind=ReviewSubjectKind(row["subject_kind"]),
        subject_id=row["subject_id"],
        flag=ReviewFlag(
            flag_type=ReviewFlagType(row["flag_type"]),
            reason=row["reason"],
            state=ReviewFlagState(row["state"]),
        ),
        occurred_at=_from_iso(row["occurred_at"]),
        closes_flag_id=row["closes_flag_id"],
    )


def _per_stage_to_json(per_stage: tuple[StageReport, ...]) -> str:
    return json.dumps(
        [
            {"stage": report.stage, "message": report.message, "counts": report.counts}
            for report in per_stage
        ]
    )


def _per_stage_from_json(text: str) -> tuple[StageReport, ...]:
    payload = json.loads(text)
    return tuple(
        StageReport(
            stage=str(entry["stage"]),
            message=entry["message"],
            counts=tuple((str(key), int(count)) for key, count in entry["counts"]),
        )
        for entry in payload
    )


def _run_from_row(row: sqlite3.Row) -> PipelineRun:
    return PipelineRun(
        run_id=row["run_id"],
        flow=PipelineFlow(row["flow"]),
        client_rfc=Rfc(row["client_rfc"]),
        status=JobStatus(row["status"]),
        started_at=_from_iso(row["started_at"]),
        period=row["period"],
        failed_stage=row["failed_stage"],
        per_stage=_per_stage_from_json(row["per_stage_json"]),
        finished_at=_from_iso(row["finished_at"]) if row["finished_at"] is not None else None,
    )


class SqliteDocumentRepository:
    """DocumentRepository over the `documents` projection (§4).

    A re-save of the same ``(contributor_rfc, uuid, source_hash)`` identity runs a targeted
    UPDATE of the projection fields only — never ``INSERT OR REPLACE``, which would
    delete and reinsert the row (and later cascade an FK delete) — and the
    identity fields stay write-once. A same-UUID/different-hash save *for the same
    contributor* is an integrity conflict (§6) and the stored row is left untouched; the
    same UUID under a different contributor is a different document, because one CFDI
    belongs to both sides' books (§4/§7).

    ``commit=False`` makes the write durable only when an explicit unit of work
    (M2.8's per-document transaction) says so: this repository's own COMMIT would
    otherwise end that unit early.
    """

    def __init__(self, conn: sqlite3.Connection, *, commit: bool = True) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._commit_writes = commit
        self._conn.execute(_CREATE_DOCUMENTS)
        self._conn.execute(_CREATE_DOCUMENTS_BY_UUID)

    def save(self, record: DocumentRecord) -> None:
        incoming = replace(
            record,
            first_seen_at=_utc(record.first_seen_at),
            last_seen_at=_utc(record.last_seen_at),
        )
        existing = self._conn.execute(
            _SELECT_DOCUMENT, (incoming.contributor_rfc.value, incoming.uuid.value)
        ).fetchone()
        if existing is None:
            self._conn.execute(
                _INSERT_DOCUMENT,
                (
                    incoming.uuid.value,
                    incoming.contributor_rfc.value,
                    incoming.perspective.value,
                    incoming.tipo,
                    incoming.version,
                    incoming.moneda,
                    incoming.emisor_rfc.value,
                    incoming.receptor_rfc.value if incoming.receptor_rfc is not None else None,
                    incoming.source_hash,
                    incoming.fecha.isoformat() if incoming.fecha is not None else None,
                    _iso(incoming.first_seen_at),
                    _iso(incoming.last_seen_at),
                    incoming.last_run_id,
                ),
            )
            self._commit_write()
            return
        if existing["source_hash"] != incoming.source_hash:
            raise SourceHashConflict(
                f"document {incoming.uuid.value} of {incoming.contributor_rfc.value} already"
                " recorded with a different source hash"
            )
        self._conn.execute(
            _UPDATE_DOCUMENT_PROJECTION,
            (
                _iso(max(_from_iso(existing["last_seen_at"]), incoming.last_seen_at)),
                incoming.last_run_id,
                incoming.contributor_rfc.value,
                incoming.uuid.value,
            ),
        )
        self._commit_write()

    def get(self, contributor_rfc: Rfc, uuid: Uuid) -> DocumentRecord | None:
        """One contributor's view of one document — the only identity a document has (§4)."""
        row = self._conn.execute(_SELECT_DOCUMENT, (contributor_rfc.value, uuid.value)).fetchone()
        return None if row is None else _document_from_row(row)

    def _commit_write(self) -> None:
        if self._commit_writes:
            self._conn.commit()


class SqliteFiscalEventStore:
    """FiscalEventStore over the append-only `fiscal_events` table (§4).

    ``ON CONFLICT DO NOTHING`` (never ``INSERT OR REPLACE``) makes the identical
    fact an idempotent no-op while any differently-shaped fact inserts: the only
    constraint it can swallow is the row's own UNIQUE identity.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._conn.execute(_CREATE_FISCAL_EVENTS)

    def append(self, event: FiscalEvent) -> None:
        incoming = replace(
            event,
            effective_at=_utc(event.effective_at),
            recorded_at=_utc(event.recorded_at),
        )
        self._conn.execute(
            _INSERT_EVENT,
            (
                incoming.uuid.value,
                incoming.contributor_rfc.value,
                incoming.kind,
                _iso(incoming.effective_at),
                _iso(incoming.recorded_at),
                incoming.source_hash,
                incoming.detail_json,
            ),
        )
        self._conn.commit()

    def for_uuid(self, uuid: Uuid) -> tuple[FiscalEvent, ...]:
        rows = self._conn.execute(_SELECT_EVENTS, (uuid.value,)).fetchall()
        return tuple(_event_from_row(row) for row in rows)


class SqliteMetadataSnapshotStore:
    """MetadataSnapshotStore over the append-only `metadata_snapshots` table (§6).

    ``status`` is stored as the received fiscal word and mapped to the domain enum on read
    (§8a/metadata-snapshot-representation); the word never reaches the domain. ``ON CONFLICT DO
    NOTHING`` (never ``INSERT OR REPLACE``) makes identical evidence an idempotent no-op while a
    refreshed observation inserts, so the history only ever grows.

    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._conn.execute(_CREATE_METADATA_SNAPSHOTS)

    def append(self, snapshot: MetadataSnapshot) -> None:
        self._conn.execute(
            _INSERT_METADATA,
            (
                snapshot.uuid.value,
                snapshot.contributor_rfc.value,
                _status_word(snapshot.status),
                snapshot.cancellation_date.isoformat()
                if snapshot.cancellation_date is not None
                else None,
                snapshot.cancellation_reason,
                snapshot.substitution_uuid.value
                if snapshot.substitution_uuid is not None
                else None,
                _iso(snapshot.retrieved_at),
                snapshot.source_hash,
            ),
        )
        self._conn.commit()

    def latest_for(self, contributor_rfc: Rfc, uuid: Uuid) -> MetadataSnapshot | None:
        row = self._conn.execute(
            _SELECT_LATEST_METADATA, (uuid.value, contributor_rfc.value)
        ).fetchone()
        return _metadata_from_row(row) if row is not None else None


class SqliteContributorProfileRepository:
    """ContributorProfileRepository over `contributor_profiles` (§7a).

    ``(client_rfc, profile_version)`` is the primary key: an existing version is
    never updated in place — identical content is a no-op, different content is an
    ``ImmutableRecordConflict`` (a correction is a new version).

    A profile version is written as one unit: the parent row plus one
    `profile_obligaciones` row per obligation. Nothing may land without the other, so a
    failure while writing the obligations rolls the parent row back too. That rollback
    only happens when this repository owns the transaction (``commit=True``, the
    default): M2.8 wires stores with ``commit=False`` inside ``SqliteUnitOfWork``, where
    the unit owns COMMIT *and* ROLLBACK — rolling back there would end the unit's
    transaction behind its back and break its all-or-nothing guarantee.
    """

    def __init__(self, conn: sqlite3.Connection, *, commit: bool = True) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._commit_writes = commit
        self._conn.execute(_CREATE_CONTRIBUTOR_PROFILES)
        self._conn.execute(_CREATE_PROFILE_OBLIGACIONES)

    def save(self, record: ContributorProfileRecord) -> None:
        incoming = replace(
            record,
            csf_obtained_at=_utc(record.csf_obtained_at),
            recorded_at=_utc(record.recorded_at),
        )
        existing = self._conn.execute(
            _SELECT_PROFILE, (incoming.profile.rfc.value, incoming.profile_version)
        ).fetchone()
        if existing is not None:
            if self._record_from_row(existing) != incoming:
                raise ImmutableRecordConflict(
                    f"profile {incoming.profile.rfc.value} version "
                    f"{incoming.profile_version} already recorded with different content"
                )
            return  # identical re-save: idempotent no-op
        start = incoming.profile.fecha_inicio_operaciones
        try:
            self._conn.execute(
                _INSERT_PROFILE,
                (
                    incoming.profile.rfc.value,
                    incoming.profile_version,
                    incoming.profile.nombre,
                    incoming.profile.persona_tipo.value,
                    incoming.profile.regimen_fiscal.code,
                    incoming.profile.regimen_fiscal.description,
                    incoming.profile.situacion_fiscal.value,
                    start.isoformat() if start is not None else None,
                    incoming.profile.codigo_postal,
                    incoming.csf_hash,
                    _iso(incoming.csf_obtained_at),
                    _iso(incoming.recorded_at),
                ),
            )
            self._conn.executemany(
                _INSERT_OBLIGACION,
                [
                    (
                        incoming.profile.rfc.value,
                        incoming.profile_version,
                        ordinal,
                        obligacion.code,
                        obligacion.description,
                    )
                    for ordinal, obligacion in enumerate(incoming.profile.obligaciones)
                ],
            )
        except BaseException:
            if self._commit_writes:
                self._conn.rollback()
            raise
        self._commit_write()

    def get(self, client_rfc: Rfc, profile_version: int) -> ContributorProfileRecord | None:
        row = self._conn.execute(_SELECT_PROFILE, (client_rfc.value, profile_version)).fetchone()
        return None if row is None else self._record_from_row(row)

    def latest(self, client_rfc: Rfc) -> ContributorProfileRecord | None:
        row = self._conn.execute(_SELECT_LATEST_PROFILE, (client_rfc.value,)).fetchone()
        return None if row is None else self._record_from_row(row)

    def _record_from_row(self, row: sqlite3.Row) -> ContributorProfileRecord:
        return _profile_from_row(
            row,
            self._obligaciones(row["client_rfc"], row["profile_version"]),
        )

    def _obligaciones(self, client_rfc: str, profile_version: int) -> tuple[ObligacionFiscal, ...]:
        rows = self._conn.execute(_SELECT_OBLIGACIONES, (client_rfc, profile_version)).fetchall()
        return tuple(ObligacionFiscal(row["code"], row["description"]) for row in rows)

    def _commit_write(self) -> None:
        if self._commit_writes:
            self._conn.commit()


class SqliteCsfArtifactRepository:
    """CsfArtifactRepository over `csf_artifacts`, keyed by the content hash (§7a)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._conn.execute(_CREATE_CSF_ARTIFACTS)

    def record(self, artifact: CsfArtifact) -> None:
        incoming = replace(artifact, recorded_at=_utc(artifact.recorded_at))
        existing = self._conn.execute(_SELECT_CSF_ARTIFACT, (incoming.sha256,)).fetchone()
        if existing is not None:
            if _artifact_from_row(existing) != incoming:
                raise ImmutableRecordConflict(
                    f"CSF artifact {incoming.sha256} already recorded with different content"
                )
            return  # identical re-record: idempotent no-op
        self._conn.execute(
            _INSERT_CSF_ARTIFACT,
            (incoming.sha256, incoming.stored_path, _iso(incoming.recorded_at)),
        )
        self._conn.commit()

    def get(self, sha256: str) -> CsfArtifact | None:
        row = self._conn.execute(_SELECT_CSF_ARTIFACT, (sha256,)).fetchone()
        return None if row is None else _artifact_from_row(row)


class SqliteReviewFlagStore:
    """ReviewFlagStore over `review_flags`: additive open/close facts (§8).

    The opening row is never updated: closing inserts a second row whose
    ``closes_flag_id`` (UNIQUE) points at it, so an accidental double closure
    cannot duplicate the fact.

    ``commit=False`` makes the fact durable only when an explicit unit of work
    (M2.8's per-document transaction) says so, so a flag and the document it
    belongs to can never survive one another.
    """

    def __init__(self, conn: sqlite3.Connection, *, commit: bool = True) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._commit_writes = commit
        self._conn.execute(_CREATE_REVIEW_FLAGS)

    def open_flag(
        self,
        *,
        subject_kind: ReviewSubjectKind,
        subject_id: str,
        flag: ReviewFlag,
        occurred_at: datetime,
    ) -> ReviewFlagRecord:
        cursor = self._conn.execute(
            _INSERT_FLAG,
            (
                subject_kind.value,
                subject_id,
                flag.flag_type.value,
                flag.reason,
                ReviewFlagState.OPEN.value,  # an opening fact is always OPEN
                _iso(_utc(occurred_at)),
                None,
            ),
        )
        self._commit_write()
        return self._row(cursor.lastrowid)

    def close_flag(self, *, flag_id: int, occurred_at: datetime) -> ReviewFlagRecord:
        opening = self._conn.execute(_SELECT_FLAG, (flag_id,)).fetchone()
        if opening is None or opening["closes_flag_id"] is not None:
            raise ReviewFlagNotFound(f"no open review flag with flag_id {flag_id}")
        existing = self._conn.execute(_SELECT_FLAG_CLOSURE, (flag_id,)).fetchone()
        if existing is not None:
            return _flag_from_row(existing)  # the first closure is the fact
        opened = _flag_from_row(opening)
        cursor = self._conn.execute(
            _INSERT_FLAG,
            (
                opened.subject_kind.value,
                opened.subject_id,
                opened.flag.flag_type.value,
                opened.flag.reason,
                ReviewFlagState.CLOSED.value,
                _iso(_utc(occurred_at)),
                flag_id,
            ),
        )
        self._commit_write()
        return self._row(cursor.lastrowid)

    def open_flags(
        self, subject_kind: ReviewSubjectKind, subject_id: str
    ) -> tuple[ReviewFlagRecord, ...]:
        rows = self._conn.execute(_SELECT_OPEN_FLAGS, (subject_kind.value, subject_id)).fetchall()
        return tuple(_flag_from_row(row) for row in rows)

    def history(
        self, subject_kind: ReviewSubjectKind, subject_id: str
    ) -> tuple[ReviewFlagRecord, ...]:
        rows = self._conn.execute(_SELECT_FLAGS, (subject_kind.value, subject_id)).fetchall()
        return tuple(_flag_from_row(row) for row in rows)

    def _row(self, flag_id: int | None) -> ReviewFlagRecord:
        if flag_id is None:  # pragma: no cover - sqlite reports it after INSERT
            raise ReviewFlagNotFound("sqlite did not report the new review flag id")
        row = self._conn.execute(_SELECT_FLAG, (flag_id,)).fetchone()
        if row is None:  # pragma: no cover - the row was just inserted
            raise ReviewFlagNotFound(f"no review flag with flag_id {flag_id}")
        return _flag_from_row(row)

    def _commit_write(self) -> None:
        if self._commit_writes:
            self._conn.commit()


class SqlitePipelineRunRepository:
    """PipelineRunRepository over `pipeline_runs` (mutable processing state, §7)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._conn.execute(_CREATE_PIPELINE_RUNS)

    def save(self, run: PipelineRun) -> None:
        self._conn.execute(
            _UPSERT_RUN,
            (
                run.run_id,
                run.flow.value,
                run.client_rfc.value,
                run.period,
                run.status.value,
                run.failed_stage,
                _per_stage_to_json(run.per_stage),
                _iso(run.started_at),
                _iso(run.finished_at) if run.finished_at is not None else None,
            ),
        )
        self._conn.commit()

    def get(self, run_id: str) -> PipelineRun | None:
        row = self._conn.execute(_SELECT_RUN, (run_id,)).fetchone()
        return None if row is None else _run_from_row(row)

    def for_client(self, client_rfc: Rfc) -> tuple[PipelineRun, ...]:
        rows = self._conn.execute(_SELECT_RUNS_FOR_CLIENT, (client_rfc.value,)).fetchall()
        return tuple(_run_from_row(row) for row in rows)


def _journal_line_from_row(row: sqlite3.Row) -> JournalLineRecord:
    return JournalLineRecord(
        account_role=AccountRole(row["account_role"]),
        line_key=row["line_key"],
        ordinal=int(row["ordinal"]),
        side=LineSide(row["side"]),
        amount=amount_from_text(row["amount"]),
        resolved_account=row["resolved_account"],
    )


def _journal_entry_from_row(
    row: sqlite3.Row, lines: tuple[JournalLineRecord, ...]
) -> JournalEntryRecord:
    """One `journal_entries` row (joined with its snapshot) as the aggregate it recorded.

    A missing ``policy_version`` means the entry exists without the evidence
    §8/posting-eligibility-gate records with it — a half-written posting, which ``append`` cannot
    produce (the three rows share one transaction). It is refused loudly rather than read as an
    entry whose policy version was blank: an unreadable posting is store corruption, and quietly
    reconstructing a lesser fact from it would be the same mistake
    §8/posting-state-vs-review-state exists to prevent.

    """
    if row["policy_version"] is None:
        raise ValueError(
            f"journal entry {row['entry_key']} has no posting snapshot: "
            "§8/posting-eligibility-gate records the"
            " policy version with the posting, so half a posting is no posting"
        )
    return JournalEntryRecord(
        entry_key=row["entry_key"],
        contributor_rfc=Rfc(row["contributor_rfc"]),
        source_uuid=Uuid(row["source_uuid"]),
        source_hash=row["source_hash"],
        rule_id=row["rule_id"],
        rule_version=row["rule_version"],
        mapping_version=row["mapping_version"],
        policy_version=row["policy_version"],
        posting_state=PostingState(row["posting_state"]),
        entry_date=date.fromisoformat(row["entry_date"]),
        recorded_at=_from_iso(row["recorded_at"]),
        assumptions=decode_assumptions(row["assumptions"]),
        lines=lines,
        valuation_date=(
            None if row["valuation_date"] is None else date.fromisoformat(row["valuation_date"])
        ),
        valuation_source=(
            None if row["valuation_source"] is None else FXSource(row["valuation_source"])
        ),
        valuation_rate=(None if row["valuation_rate"] is None else Decimal(row["valuation_rate"])),
    )


class SqliteJournalEntryStore:
    """JournalEntryStore over `journal_entries` + `journal_lines` + `posting_snapshot`.

    One posting is three writes — the entry, its legs, and the evidence
    §8/posting-eligibility-gate records with it — and they are written together (`append` commits
    once, at the end; any failure rolls the transaction back) so a reader can never meet half of
    one.

    Nothing here decides *what* a posting is: the record arrives complete, with
    ``JournalEntryRecord``'s POSTED-needs-an-account invariant already enforced, so the adapter's
    whole job is to write it once and truthfully. Append-only, by the same machinery as the
    ledger — the §8/idempotency-fingerprint ``entry_key`` is the primary key and the table's
    guards refuse UPDATE/DELETE — and idempotent the same way ``SqliteFiscalEventStore`` is: the
    identical record re-appended is a no-op, while a *different* record under the same key is an
    ``ImmutableRecordConflict``. That check runs before anything is written, so the refusal can
    name what is already recorded instead of leaving a partially-inserted posting behind.

    ``commit=False`` makes the posting durable only when an explicit unit of work says so (the
    M2.8 convention): a posting is one fact, but it may belong to a larger one, and this store's
    own COMMIT would end that unit early. In that mode rollback is the unit of work's business
    too — this store never rolls back a transaction it did not begin.

    """

    def __init__(self, conn: sqlite3.Connection, *, commit: bool = True) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn
        self._commit_writes = commit
        self._conn.execute(_CREATE_JOURNAL_ENTRIES)
        self._conn.execute(_CREATE_JOURNAL_LINES)
        self._conn.execute(_CREATE_POSTING_SNAPSHOT)

    def append(self, record: JournalEntryRecord) -> None:
        incoming = replace(record, recorded_at=_utc(record.recorded_at))
        existing = self._row(incoming.entry_key)
        if existing is not None:
            if self._record(existing) != incoming:
                raise ImmutableRecordConflict(
                    f"journal entry {incoming.entry_key} is already recorded with different"
                    " content: a posting state is assigned once (§8/posting-state-vs-review-state)"
                )
            return  # identical re-append: idempotent no-op
        try:
            self._insert(incoming)
        except sqlite3.IntegrityError:
            if self._commit_writes:
                self._conn.rollback()  # one posting: all three rows, or none of them
            raise
        self._commit_write()

    def get(self, entry_key: str) -> JournalEntryRecord | None:
        row = self._row(entry_key)
        return None if row is None else self._record(row)

    def for_source(self, contributor_rfc: Rfc, source_uuid: Uuid) -> tuple[JournalEntryRecord, ...]:
        rows = self._conn.execute(
            _SELECT_JOURNAL_ENTRIES_FOR_SOURCE,
            (contributor_rfc.value, source_uuid.value),
        ).fetchall()
        return tuple(self._record(row) for row in rows)

    def mapping_versions(self, contributor_rfc: Rfc) -> tuple[str, ...]:
        rows = self._conn.execute(
            "SELECT DISTINCT mapping_version FROM journal_entries WHERE contributor_rfc = ?",
            (contributor_rfc.value,),
        ).fetchall()
        return tuple(str(row["mapping_version"]) for row in rows)

    def _insert(self, record: JournalEntryRecord) -> None:
        self._conn.execute(
            _INSERT_JOURNAL_ENTRY,
            (
                record.entry_key,
                record.contributor_rfc.value,
                record.source_uuid.value,
                record.source_hash,
                record.rule_id,
                record.rule_version,
                record.mapping_version,
                record.posting_state.value,
                record.entry_date.isoformat(),
                _iso(record.recorded_at),
                encode_assumptions(record.assumptions),
            ),
        )
        for line in record.lines:
            self._conn.execute(
                _INSERT_JOURNAL_LINE,
                (
                    record.entry_key,
                    line.ordinal,
                    line.line_key,
                    line.account_role.value,
                    line.side.value,
                    amount_as_text(line.amount),
                    line.resolved_account,
                ),
            )
        self._conn.execute(
            _INSERT_POSTING_SNAPSHOT,
            (
                record.entry_key,
                record.source_hash,
                record.rule_version,
                record.policy_version,
                record.mapping_version,
                _iso(record.recorded_at),
                None if record.valuation_date is None else record.valuation_date.isoformat(),
                None if record.valuation_source is None else record.valuation_source.value,
                None if record.valuation_rate is None else format(record.valuation_rate, "f"),
            ),
        )

    def _row(self, entry_key: str) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._conn.execute(_SELECT_JOURNAL_ENTRY, (entry_key,)).fetchone()
        return row

    def _record(self, row: sqlite3.Row) -> JournalEntryRecord:
        lines = self._conn.execute(_SELECT_JOURNAL_LINES, (row["entry_key"],)).fetchall()
        return _journal_entry_from_row(row, tuple(_journal_line_from_row(line) for line in lines))

    def _commit_write(self) -> None:
        if self._commit_writes:
            self._conn.commit()


#: One client's journal rows for one ``YYYY-MM``, selected by the entry's own date (§7).
#: ``substr`` rather than a range keeps the comparison lexical on the stored ISO date, which
#: is how every other date column in this schema is compared.
_SELECT_JOURNAL_ENTRIES_FOR_PERIOD = f"""
SELECT {_JOURNAL_ENTRY_COLUMNS}
FROM journal_entries AS e LEFT JOIN posting_snapshot AS s ON s.entry_key = e.entry_key
WHERE e.contributor_rfc = ? AND substr(e.entry_date, 1, 7) = ?
ORDER BY e.entry_date, e.recorded_at, e.entry_key
"""

#: One client's documents, in UUID order — the archive an M4 report reads (§4).
_SELECT_DOCUMENTS_FOR_CLIENT = f"""
SELECT {_DOCUMENT_COLUMNS} FROM documents WHERE contributor_rfc = ? ORDER BY uuid
"""


class SqliteLedgerQuery:
    """Implements `application.ports.ledger_query.LedgerQuery` over the SQLite tables.

    Read-only: no INSERT, no UPDATE, no transaction of its own. It creates nothing either —
    the tables belong to the stores that write them (`SqliteDocumentRepository`,
    `SqliteJournalEntryStore`), and a reader that silently created an empty journal would
    turn "the report ran before the accounting stage" into "the period had no entries".

    The two selects are ordered in SQL, so the order a report is written in is the database's
    answer rather than Python's, and the in-memory adapter orders the same way.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        self._conn = conn

    def entries_for(self, contributor_rfc: Rfc, period: str) -> tuple[JournalEntryRecord, ...]:
        """The client's records dated in ``period``, decoded through the journal codec."""
        rows = self._conn.execute(
            _SELECT_JOURNAL_ENTRIES_FOR_PERIOD, (contributor_rfc.value, period)
        ).fetchall()
        return tuple(self._record(row) for row in rows)

    def documents_for(self, contributor_rfc: Rfc) -> tuple[DocumentRecord, ...]:
        """The client's document projection, in UUID order."""
        rows = self._conn.execute(_SELECT_DOCUMENTS_FOR_CLIENT, (contributor_rfc.value,)).fetchall()
        return tuple(_document_from_row(row) for row in rows)

    def _record(self, row: sqlite3.Row) -> JournalEntryRecord:
        lines = self._conn.execute(_SELECT_JOURNAL_LINES, (row["entry_key"],)).fetchall()
        return _journal_entry_from_row(row, tuple(_journal_line_from_row(line) for line in lines))
