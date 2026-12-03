"""M4: the period reader both persistence adapters must answer identically.

The report is only as trustworthy as this seam: if SQLite and the in-memory store disagreed
about *which* entries belong to a period, or about their order, a golden workbook would be a
claim about one store rather than about the ledger. So every case below runs against both.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from sat_descarga_masiva.contabilidad.journal import (
    JournalEntryRecord,
    JournalLineRecord,
    LineSide,
    PostingState,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryDocumentRepository,
    InMemoryJournalEntryStore,
    InMemoryLedgerQuery,
)
from sat_descarga_masiva.infrastructure.persistence.sqlite import (
    SqliteDocumentRepository,
    SqliteJournalEntryStore,
    SqliteLedgerQuery,
)

CLIENT = Rfc("AAA010101AAA")
OTHER = Rfc("BBB010101BBB")
HASH = "c" * 64
RECORDED = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)
MAY = date(2024, 5, 15)
JUNE = date(2024, 6, 2)


def _uuid(last: str) -> Uuid:
    return Uuid(f"333E4567-E89B-12D3-A456-{int(last):012d}")


def _record(
    *, uuid: Uuid, entry_date: date, rule_id: str = "4.3", contributor: Rfc = CLIENT
) -> JournalEntryRecord:
    """One balanced posting, keyed the way §8/idempotency-fingerprint keys it."""
    amount = NormalizedAmount(Decimal("100.00"))
    return JournalEntryRecord(
        entry_key=f"{contributor.value}|{uuid.value}|{rule_id}|1",
        contributor_rfc=contributor,
        source_uuid=uuid,
        source_hash=HASH,
        rule_id=rule_id,
        rule_version="1",
        mapping_version="2026.01",
        policy_version="2",
        posting_state=PostingState.POSTED,
        entry_date=entry_date,
        recorded_at=RECORDED,
        lines=(
            JournalLineRecord(
                account_role=AccountRole.GASTO,
                line_key="base",
                ordinal=0,
                side=LineSide.DEBE,
                amount=amount,
                resolved_account="601-001",
            ),
            JournalLineRecord(
                account_role=AccountRole.CLEARING,
                line_key="cash",
                ordinal=1,
                side=LineSide.HABER,
                amount=amount,
                resolved_account="102-099",
            ),
        ),
    )


def _document(uuid: Uuid, *, contributor: Rfc = CLIENT) -> DocumentRecord:
    return DocumentRecord(
        uuid=uuid,
        contributor_rfc=contributor,
        perspective=Perspective.RECIBIDO,
        tipo="I",
        version="4.0",
        source_hash=HASH,
        emisor_rfc=OTHER,
        receptor_rfc=contributor,
        first_seen_at=RECORDED,
        last_seen_at=RECORDED,
    )


@dataclass(frozen=True)
class _Store:
    """One wired adapter pair: the reader plus the stores that wrote it."""

    query: InMemoryLedgerQuery | SqliteLedgerQuery
    journal: InMemoryJournalEntryStore | SqliteJournalEntryStore
    documents: InMemoryDocumentRepository | SqliteDocumentRepository


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[_Store]:
    """The same ledger shape over both adapters, so no case can pass in only one."""
    if request.param == "memory":
        journal = InMemoryJournalEntryStore()
        documents = InMemoryDocumentRepository()
        yield _Store(InMemoryLedgerQuery(journal, documents), journal, documents)
        return
    connection = sqlite3.connect(tmp_path / "ledger.db")
    journal = SqliteJournalEntryStore(connection)
    documents = SqliteDocumentRepository(connection)
    yield _Store(SqliteLedgerQuery(connection), journal, documents)
    connection.close()


def test_an_entry_belongs_to_the_month_it_is_dated_in(store: _Store) -> None:
    store.journal.append(_record(uuid=_uuid("1"), entry_date=MAY))
    store.journal.append(_record(uuid=_uuid("2"), entry_date=JUNE))

    assert [entry.source_uuid for entry in store.query.entries_for(CLIENT, "2024-05")] == [
        _uuid("1")
    ]
    assert [entry.source_uuid for entry in store.query.entries_for(CLIENT, "2024-06")] == [
        _uuid("2")
    ]
    assert store.query.entries_for(CLIENT, "2024-07") == ()


def test_another_client_s_books_are_not_this_client_s(store: _Store) -> None:
    store.journal.append(_record(uuid=_uuid("1"), entry_date=MAY))
    store.journal.append(_record(uuid=_uuid("2"), entry_date=MAY, contributor=OTHER))

    assert [entry.source_uuid for entry in store.query.entries_for(CLIENT, "2024-05")] == [
        _uuid("1")
    ]


def test_entries_are_read_in_the_order_the_report_is_written_in(store: _Store) -> None:
    later = _record(uuid=_uuid("9"), entry_date=MAY)
    earlier = _record(uuid=_uuid("1"), entry_date=MAY)
    store.journal.append(later)
    store.journal.append(earlier)

    dates = [entry.entry_date for entry in store.query.entries_for(CLIENT, "2024-05")]
    assert dates == [MAY, MAY]
    # The total order is (entry_date, recorded_at, entry_key), so two entries of one day are
    # ordered by the key they were written under — never by insertion order.
    keys = [entry.entry_key for entry in store.query.entries_for(CLIENT, "2024-05")]
    assert keys == sorted(keys)


def test_the_archive_answers_by_uuid_and_only_for_this_client(store: _Store) -> None:
    store.documents.save(_document(_uuid("2")))
    store.documents.save(_document(_uuid("1")))
    store.documents.save(_document(_uuid("3"), contributor=OTHER))

    assert [document.uuid for document in store.query.documents_for(CLIENT)] == [
        _uuid("1"),
        _uuid("2"),
    ]


def test_both_adapters_answer_the_same_rows(tmp_path: Path) -> None:
    """The contract that makes a golden workbook a statement about the ledger (§4)."""
    memory_journal = InMemoryJournalEntryStore()
    memory_documents = InMemoryDocumentRepository()
    connection = sqlite3.connect(tmp_path / "both.db")
    sqlite_journal = SqliteJournalEntryStore(connection)
    sqlite_documents = SqliteDocumentRepository(connection)
    record = _record(uuid=_uuid("1"), entry_date=MAY)
    document = _document(_uuid("1"))
    for journal in (memory_journal, sqlite_journal):
        journal.append(record)
    for documents in (memory_documents, sqlite_documents):
        documents.save(document)

    memory = InMemoryLedgerQuery(memory_journal, memory_documents)
    sqlite = SqliteLedgerQuery(connection)
    assert memory.entries_for(CLIENT, "2024-05") == sqlite.entries_for(CLIENT, "2024-05")
    assert memory.documents_for(CLIENT) == sqlite.documents_for(CLIENT)
    connection.close()
