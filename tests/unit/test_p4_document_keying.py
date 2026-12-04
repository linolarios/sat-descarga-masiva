"""P4: a document's identity is ``(contributor_rfc, uuid)`` — proved on the real database (§4).

One CFDI belongs to two taxpayers' books at once: the receiver books it as a recibido and the
issuer as an emitido. With ``uuid`` alone as the primary key the second save reads as a re-save
of the first's projection, so B's document is recorded as A's — silently, and only until
somebody compares the two rows.

These tests are the acceptance criterion for the composite key, and they use the SQLite adapter
on a real file, because the key *is* the schema:

- two taxpayers, one UUID, two perspectives ⇒ two rows with their own facts;
- the same taxpayer re-saving the same document updates only the projection fields;
- a same-UUID/different-hash save is that taxpayer's conflict, never a cross-book overwrite;
- a fresh database is created with the composite key (there is no migration: development
  databases are recreated, by decision).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from sat_descarga_masiva.domain.errors import SourceHashConflict
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.source import sha256_hex
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.infrastructure.persistence.sqlite import (
    SCHEMA_VERSION,
    SqliteDocumentRepository,
    open_database,
)

A = Rfc("AAA010101AAA")
B = Rfc("BBB010101BBB")
UID = Uuid("4e80345d-917f-40bb-a98f-4a73939353c5")
HASH_A = sha256_hex(b"cfdi-a")
HASH_B = sha256_hex(b"cfdi-b")
T0 = datetime(2026, 1, 1, tzinfo=UTC)
T1 = datetime(2026, 1, 2, tzinfo=UTC)


def _document(
    *,
    contributor: Rfc = A,
    perspective: Perspective = Perspective.RECIBIDO,
    source_hash: str = HASH_A,
    last_seen_at: datetime = T0,
    last_run_id: str = "run-1",
    fecha: date | None = date(2026, 1, 1),
) -> DocumentRecord:
    """One projection: A receives from B, or B issues to A — the same CFDI, two books."""
    emitido = perspective is Perspective.EMITIDO
    return DocumentRecord(
        uuid=UID,
        contributor_rfc=contributor,
        perspective=perspective,
        tipo="I",
        version="4.0",
        source_hash=source_hash,
        emisor_rfc=B if emitido else A,
        receptor_rfc=A if emitido else B,
        first_seen_at=T0,
        last_seen_at=last_seen_at,
        moneda="MXN",
        last_run_id=last_run_id,
        fecha=fecha,
    )


@pytest.fixture()
def repository(tmp_path: Path) -> SqliteDocumentRepository:
    return SqliteDocumentRepository(open_database(tmp_path / "sat-descarga.sqlite3"))


def test_a_fresh_database_is_created_with_the_composite_key(tmp_path: Path) -> None:
    database = tmp_path / "sat-descarga.sqlite3"
    open_database(database)

    connection = sqlite3.connect(str(database))
    try:
        info = list(connection.execute("PRAGMA table_info(documents)"))
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    finally:
        connection.close()

    primary_key = [row[1] for row in info if row[5]]
    assert primary_key == ["contributor_rfc", "uuid"]
    assert version == SCHEMA_VERSION


def test_two_taxpayers_hold_the_same_uuid_as_two_documents(
    repository: SqliteDocumentRepository,
) -> None:
    repository.save(_document())
    repository.save(
        _document(
            contributor=B,
            perspective=Perspective.EMITIDO,
            source_hash=HASH_B,
            last_seen_at=T1,
            last_run_id="run-b",
        )
    )

    mine = repository.get(A, UID)
    theirs = repository.get(B, UID)

    assert mine is not None and theirs is not None
    assert (mine.perspective, theirs.perspective) == (
        Perspective.RECIBIDO,
        Perspective.EMITIDO,
    )
    assert (mine.source_hash, theirs.source_hash) == (HASH_A, HASH_B)
    assert (mine.last_run_id, theirs.last_run_id) == ("run-1", "run-b")
    assert (mine.receptor_rfc, theirs.emisor_rfc) == (B, B), "each row keeps its own sides"


def test_a_resave_updates_only_the_projection_fields(
    repository: SqliteDocumentRepository,
) -> None:
    repository.save(_document())
    repository.save(_document(last_seen_at=T1, last_run_id="run-2"))

    stored = repository.get(A, UID)

    assert stored is not None
    assert (stored.last_seen_at, stored.last_run_id) == (T1, "run-2")
    assert stored.first_seen_at == T0, "the first observation is identity"


def test_the_fiscal_date_round_trips_and_a_resave_cannot_move_it(
    repository: SqliteDocumentRepository,
) -> None:
    """§8a/fiscal-document-fecha: the header date is what a period selects by, so it is stored
    with the projection — and, like every other identity fact, write-once (§6)."""
    repository.save(_document(fecha=date(2026, 1, 15)))

    stored = repository.get(A, UID)
    assert stored is not None
    assert stored.fecha == date(2026, 1, 15)

    repository.save(_document(fecha=date(2026, 2, 1), last_seen_at=T1, last_run_id="run-2"))
    moved = repository.get(A, UID)
    assert moved is not None
    assert moved.fecha == date(2026, 1, 15), "a re-save moves last_seen_at, never the date"


def test_a_document_that_states_no_date_is_stored_without_one(
    repository: SqliteDocumentRepository,
) -> None:
    """No date is invented: the column is NULL and no period will claim the document."""
    repository.save(_document(fecha=None))

    stored = repository.get(A, UID)
    assert stored is not None
    assert stored.fecha is None


def test_one_taxpayers_conflict_is_not_anothers_overwrite(
    repository: SqliteDocumentRepository,
) -> None:
    repository.save(_document())
    repository.save(_document(contributor=B, source_hash=HASH_B))

    with pytest.raises(SourceHashConflict):
        repository.save(_document(contributor=B, source_hash=HASH_A))

    mine = repository.get(A, UID)
    theirs = repository.get(B, UID)
    assert mine is not None and theirs is not None
    assert (mine.source_hash, theirs.source_hash) == (HASH_A, HASH_B)
