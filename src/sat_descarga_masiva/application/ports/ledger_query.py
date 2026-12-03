"""The read side of the ledger, by period — what §11 M4/M5 project from (§8/§9).

The ledger's own port (`JournalEntryStore`) answers "what was decided for this document": its
reader takes one client and one source UUID, because that is all the accounting stage ever
needs. A report needs the other question — *what does this client's books hold for this
period* — so it lives here rather than widening a frozen append-only contract.

Two consequences are deliberate:

- **read-only.** Nothing in this port writes, updates or deletes: a posting state is
  assigned once and never rewritten, so a report never mutates what it reads.
- **period-selected, never period-inferred.** ``period`` is §7's ``YYYY-MM`` and the selection
  is the entry's own ``entry_date`` — the date the entry was booked by (a document's `Fecha`
  per §8a/fiscal-document-fecha, a reversal's cancellation date per §8a/cancellation-dating,
  which is why a cancellation legitimately lands in a later month than its original).

``documents_for`` answers the archive question: which documents does this client's projection
hold at all. `Requiere_Revision`/`Catalogo_Sin_Asiento` need the documents that never became
an accounting fact, and a journal-only read cannot see them.
"""

from __future__ import annotations

from typing import Protocol

from sat_descarga_masiva.contabilidad.journal import JournalEntryRecord
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.value_objects import Rfc

__all__ = ["LedgerQuery"]


class LedgerQuery(Protocol):
    """The ledger and the document projection, read by client and period.

    Implementations answer in a total order — ``(entry_date, recorded_at, entry_key)`` for
    entries and ``(uuid)`` for documents — so two adapters cannot disagree about the order a
    report is written in and a golden workbook is reproducible.
    """

    def entries_for(self, contributor_rfc: Rfc, period: str) -> tuple[JournalEntryRecord, ...]: ...

    def documents_for(self, contributor_rfc: Rfc) -> tuple[DocumentRecord, ...]: ...
