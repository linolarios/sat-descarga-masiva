"""ExecuteExportUseCase — §11 M4's workbook for one client and period.

Orchestration only, in the M3 use case's shape: read the facts the ledger holds, hand them to
the pure projection, encode the workbook through the writer, and (when a sink is wired) store
it under §11 M4's name. It decides no accounting, re-resolves no account and derives no figure
— every number it prints came out of a posting.

The review state is read here rather than inside the projection, because reading is I/O and a
projection that opened a store would stop being a pure function (§4). Only the subjects the
period actually mentions are asked about: an entry that never posted, and each document the
period touched.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sat_descarga_masiva.application.ports.accounting import MappingProvider
from sat_descarga_masiva.application.ports.ledger_query import LedgerQuery
from sat_descarga_masiva.application.ports.output import OutputSink
from sat_descarga_masiva.application.ports.persistence import ReviewFlagStore
from sat_descarga_masiva.application.ports.report_writer import WorkbookWriter
from sat_descarga_masiva.contabilidad.journal import JournalEntryRecord
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.review import (
    ReviewFlag,
    ReviewFlagState,
    ReviewSubjectKind,
)
from sat_descarga_masiva.domain.model.value_objects import Period, Rfc
from sat_descarga_masiva.export.projection import PeriodReport, project_period

__all__ = ["ExecuteExportUseCase", "ExportResult"]


@dataclass(frozen=True)
class ExportResult:
    """What the export produced: the workbook as data, and the name it was stored under."""

    report: PeriodReport
    written_as: str | None = None

    @property
    def written(self) -> bool:
        """Did a file land? A report with no sink is still a report, just not a file."""
        return self.written_as is not None


class ExecuteExportUseCase:
    """Turn one client-period into §11 M4's nine-sheet report."""

    def __init__(
        self,
        *,
        ledger: LedgerQuery,
        mapping: MappingProvider,
        writer: WorkbookWriter,
        sink: OutputSink | None = None,
        review: ReviewFlagStore | None = None,
    ) -> None:
        self._ledger = ledger
        self._mapping = mapping
        self._writer = writer
        self._sink = sink
        self._review = review

    def execute(self, *, client_rfc: Rfc, period: str) -> ExportResult:
        """Project, encode and store one period; the period is §7's ``YYYY-MM``.

        The archive is read whole and handed over whole, because the workbook needs both answers:
        the *lookup* (an entry's counterparty may be another month's document) and the *listing*,
        which the projection scopes by each document's own recorded ``fecha``
        (§8a/fiscal-document-fecha).
        """
        validated = Period(period).value
        entries = self._ledger.entries_for(client_rfc, validated)
        documents = self._ledger.documents_for(client_rfc)
        report = project_period(
            period=validated,
            client_rfc=client_rfc,
            entries=entries,
            documents=documents,
            mapping=self._mapping.mapping_for(client_rfc),
            review_flags=self._review_flags(entries, documents),
        )
        if self._sink is None:
            return ExportResult(report=report)
        content = self._writer.write(report.workbook)
        return ExportResult(report=report, written_as=self._sink.store(report.file_name, content))

    def _review_flags(
        self,
        entries: Sequence[JournalEntryRecord],
        documents: Sequence[DocumentRecord],
    ) -> Mapping[str, tuple[ReviewFlag, ...]]:
        """Open review state for the subjects this report *prints*, or none when unwired.

        Two sources, because §8 splits review state across them: an entry that did not post
        carries its flags on the entry, and a document whose treatment was refused before any
        entry could be keyed carries them on the document — the only trace such a refusal
        leaves, and why `Requiere_Revision` asks about the archive too.
        """
        if self._review is None:
            return {}
        subjects: dict[str, tuple[ReviewSubjectKind, str]] = {}
        for entry in entries:
            subjects.setdefault(entry.entry_key, (ReviewSubjectKind.JOURNAL_ENTRY, entry.entry_key))
        for document in documents:
            subjects.setdefault(
                document.uuid.value, (ReviewSubjectKind.DOCUMENT, document.uuid.value)
            )
        flags: dict[str, tuple[ReviewFlag, ...]] = {}
        for key, (kind, subject_id) in subjects.items():
            records = self._review.open_flags(kind, subject_id)
            open_flags = tuple(
                record.flag for record in records if record.flag.state is ReviewFlagState.OPEN
            )
            if open_flags:
                flags[key] = open_flags
        return flags
