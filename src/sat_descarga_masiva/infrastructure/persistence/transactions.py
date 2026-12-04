"""SqliteUnitOfWork — the explicit per-document transaction boundary (M2.8, §4/§11 M2).

Python's ``sqlite3`` opens transactions *implicitly* before DML and holds them until
``commit()``. That is fine for a single ``save()``, but M2.8's boundary is a decision
of the application: "these writes are one document's unit of work". So this adapter
runs the connection in SQLite's own autocommit mode (``isolation_level = None``, so
the driver never opens a transaction behind our back) and issues the transaction
statements itself.

``BEGIN IMMEDIATE`` rather than the deferred default: the write lock is taken up
front, so a competing writer fails at BEGIN instead of half-way through a unit, and a
clean exit commits everything the unit wrote while any exception rolls all of it back.

Two consequences, both deliberate:

- The repositories and stores of this package must not commit inside a unit. They are
  built with ``commit=False`` (see ``SqliteDocumentRepository``/``SqliteReviewFlagStore``)
  when M2.8 wires them, because their own COMMIT would end the unit early and destroy
  the all-or-nothing guarantee.
- Units do not nest. A second ``transaction()`` while one is open raises
  ``sqlite3.OperationalError`` instead of silently flattening into the outer one; M2.8
  opens exactly one unit per document.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from threading import RLock


class SqliteUnitOfWork:
    """Implements application.ports.transactions.UnitOfWork over one SQLite connection."""

    def __init__(self, conn: sqlite3.Connection, *, lock: RLock | None = None) -> None:
        self._conn = conn
        # No implicit BEGIN: from here on, a transaction exists only because this
        # class opened one, and a stray statement autocommits instead of lingering.
        self._conn.isolation_level = None
        # A connection shared with another thread (`check_same_thread=False`) makes a
        # concurrent reader a *participant* in this transaction: its SELECT would run
        # inside the unit and could return rows this unit has not committed. SQLite
        # serializes statements; it does not isolate them. So the caller may hand in the
        # one lock that also guards those reads, and the whole unit — BEGIN, every write,
        # COMMIT/ROLLBACK — is held under it. No lock passed means the single-threaded
        # case, where the driver's own serialization is all there is to need.
        self._lock: RLock | None = lock

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Begin immediately; commit on a clean exit, roll back on any exception."""
        if self._lock is None:
            with self._unit():
                yield
            return
        with self._lock, self._unit():
            yield

    @contextmanager
    def _unit(self) -> Iterator[None]:
        """The transaction statements themselves — the boundary, and nothing else."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")
