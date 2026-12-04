"""ProcessDocumentsUseCase — the per-document process stage (M2.8, §7/§11 M2).

One batch of extracted artifacts, one document at a time:

    read -> parse -> verify -> project -> persist (one transaction per document)

Decisions, each traceable:

- **Byte identity.** The reader returns the artifact's bytes once, and that same
  object is handed to the parser and to the verifier, so the fiscal facts and the
  authenticity verdict describe the same artifact and nothing is re-serialized
  between them (§6a.3).
- **The TFD UUID is the identity** (§6): it is what the projection decides on, what
  the `documents` row is keyed by and what review facts are attached to. The
  artifact's own name is a claim to cross-check, never the identity.
- **Per-document outcomes, none of them a status.** A document whose bytes are not
  a readable CFDI is counted `failed`; one the projection quarantines is counted
  `quarantined`; one whose UUID is already recorded with different bytes is counted
  `conflicted` (``SourceHashConflict``, §6). None of the three stops the batch, and
  none writes a status anywhere: §4 keeps those truths in their own tables.
- **Store integrity is not a document outcome.** An ``ExtractionError`` from the
  reader (missing artifact, hash mismatch, unsafe name) propagates and fails the
  stage: it says *our* copy is untrustworthy, not that this CFDI is bad, and
  absorbing it would hide exactly the condition §6a.2 exists to surface.
- **Only the established parser fault is absorbed.** ``XmlParseError`` means "these
  bytes are not a CFDI we can read"; any other exception from a collaborator is a
  defect and must surface.
- **Idempotent re-runs.** The same artifact re-projects to the same
  ``(uuid, source_hash)`` identity, and open review facts are appended only for
  flags that are not already open, so a second run adds no duplicate fact.
- **The fiscal history is untouched.** The single authoritative `fiscal_events`
  ledger records observed SAT-state transitions and this stage observes none, so
  `documents` and `review_flags` are the only tables involved (§4, D5).
- **The run's period decides the batch, not the folder.** With a month reader wired and a
  period named, an artifact whose own header ``Fecha`` belongs to another month is counted
  ``out_of_period`` and skipped before the parser runs, so nothing outside the month can post
  (``fiscal/period.py``). An undatable artifact is *kept* and counted ``undated``: §8 makes it
  a review case, and a filter that erased it would hide the evidence. A caller that names no
  period keeps the older contract — the artifact set is the caller's and nothing is filtered.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from sat_descarga_masiva.application.ports.evidence_period import EvidenceMonthReader
from sat_descarga_masiva.application.ports.fiscal_parser import FiscalXmlParser
from sat_descarga_masiva.application.ports.persistence import (
    DocumentRepository,
    ReviewFlagStore,
)
from sat_descarga_masiva.application.ports.projection import DocumentProjector
from sat_descarga_masiva.application.ports.services import Clock
from sat_descarga_masiva.application.ports.signature import CfdiSignatureVerifier
from sat_descarga_masiva.application.ports.source import ExtractedXmlReader
from sat_descarga_masiva.application.ports.transactions import UnitOfWork
from sat_descarga_masiva.domain.errors import SourceHashConflict, XmlParseError
from sat_descarga_masiva.domain.model.documents import DocumentRecord
from sat_descarga_masiva.domain.model.pipeline_run import StageReport
from sat_descarga_masiva.domain.model.review import ReviewFlags, ReviewSubjectKind
from sat_descarga_masiva.domain.model.source import ExtractedXml
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.fiscal.projection import ProcessedDocument

STAGE = "fiscal"


class ProcessDocumentsUseCase:
    """Turn extracted artifacts into the current fiscal projection, one transaction each."""

    def __init__(  # noqa: PLR0913 (each collaborator is a distinct capability, none optional)
        self,
        *,
        reader: ExtractedXmlReader,
        parser: FiscalXmlParser,
        verifier: CfdiSignatureVerifier,
        projector: DocumentProjector,
        documents: DocumentRepository,
        flags: ReviewFlagStore,
        transactions: UnitOfWork,
        clock: Clock,
        months: EvidenceMonthReader | None = None,
    ) -> None:
        self._reader = reader
        self._parser = parser
        self._verifier = verifier
        self._projector = projector
        self._documents = documents
        self._flags = flags
        self._transactions = transactions
        self._clock = clock
        self._months = months

    def process(
        self,
        artifacts: tuple[ExtractedXml, ...],
        *,
        contributor_rfc: Rfc,
        run_id: str | None = None,
        on_projected: Callable[[ProcessedDocument], None] | None = None,
        period: str | None = None,
    ) -> StageReport:
        """Process a whole batch; the report counts what each document became.

        ``on_projected`` is an optional per-call hook the caller uses to observe each
        projectable document (the orchestrator collects them for the accounting stage). It runs
        *after* that document's unit of work has closed, so a hook that opens its own unit never
        nests, and it never changes an outcome: the projection has already been decided and
        persisted by the time it is called.

        ``period`` is the month this run books (§7). When it is given *and* a month reader is
        wired, a document whose own ``Fecha`` names another month is counted
        ``out_of_period`` and skipped **before** the parser sees it: it is not parsed, not
        verified, not projected, not persisted and never reaches accounting. The date read is
        the header ``Fecha`` (§8a/fiscal-document-fecha), never a folder name — the extracted
        folders classify by *tipo*, and an ``ingreso/`` file is not thereby a November one.
        That is the whole point of doing this here rather than in the screen: the ledger, the
        workbook and the DIOT all read what this stage decided.

        A document that states no readable date is *not* filtered out (``undated``): §8 makes
        it a review case, and dropping it would hide the evidence a reviewer has to look at.
        ``period=None`` means the caller already chose the set (the CLI's own path) and nothing
        is filtered at all.
        """
        parsed = 0
        quarantined = 0
        failed = 0
        conflicted = 0
        out_of_period = 0
        undated = 0
        notes: list[str] = []
        for artifact in artifacts:
            data = self._reader.read(artifact)
            if self._months is not None and period is not None:
                month = self._months.fiscal_month(data)
                if month is None:
                    undated += 1
                elif month != period:
                    out_of_period += 1
                    continue
            try:
                raw = self._parser.parse(data, artifact.sha256)
            except XmlParseError as exc:
                failed += 1
                notes.append(f"{artifact.uuid}: parser fault: {exc}")
                continue
            result = self._projector(
                raw,
                self._verifier.verify(data),
                source_hash=artifact.sha256,
                contributor_rfc=contributor_rfc,
                artifact_uuid=artifact.uuid,
            )
            if result.is_quarantined:
                quarantined += 1
                notes.append(f"{artifact.uuid}: {result.quarantine_reason}")
                continue
            uuid = result.uuid
            if uuid is None:  # pragma: no cover - only a quarantined result has no UUID
                raise RuntimeError(f"projected document {artifact.uuid} carries no TFD UUID")
            now = self._clock.now()
            try:
                with self._transactions.transaction():
                    self._documents.save(
                        _document_record(
                            result,
                            uuid,
                            contributor_rfc=contributor_rfc,
                            source_hash=artifact.sha256,
                            now=now,
                            run_id=run_id,
                        )
                    )
                    self._record_open_flags(result.review_flags, uuid, now)
            except SourceHashConflict as exc:
                # The rollback already happened on the way out of the `with`: this
                # document is the only thing that did not happen, batch continues.
                conflicted += 1
                notes.append(f"{uuid.value}: {exc}")
                continue
            parsed += 1
            if on_projected is not None:
                on_projected(result)
        if out_of_period and parsed == 0 and period is not None:
            notes.append(
                f"no evidence for {period}: {out_of_period} document(s) belong to another period"
            )
        elif parsed == 0 and not artifacts:
            notes.append("no artifacts to process: the evidence set is empty")
        return StageReport(
            stage=STAGE,
            message="; ".join(notes) if notes else None,
            counts=(
                ("parsed", parsed),
                ("quarantined", quarantined),
                ("failed", failed),
                ("conflicted", conflicted),
                ("out_of_period", out_of_period),
                ("undated", undated),
            ),
        )

    def _record_open_flags(self, review_flags: ReviewFlags, uuid: Uuid, now: datetime) -> None:
        """Append one fact per OPEN flag that is not already open for this document."""
        already_open = {
            record.flag.flag_type
            for record in self._flags.open_flags(ReviewSubjectKind.DOCUMENT, uuid.value)
        }
        for flag in review_flags.open_flags():
            if flag.flag_type in already_open:
                continue  # the open fact is already recorded: never duplicate it
            self._flags.open_flag(
                subject_kind=ReviewSubjectKind.DOCUMENT,
                subject_id=uuid.value,
                flag=flag,
                occurred_at=now,
            )


def _document_record(  # noqa: PLR0913 (these are §4's columns, not free choices)
    result: ProcessedDocument,
    uuid: Uuid,
    *,
    contributor_rfc: Rfc,
    source_hash: str,
    now: datetime,
    run_id: str | None,
) -> DocumentRecord:
    """The §4 projection row for one projectable document.

    Identity is ``(uuid, source_hash)``; the timestamps are *projection* fields, so
    this states "seen now" and lets the store keep ``first_seen_at`` write-once while
    ``last_seen_at``/``last_run_id`` move on a re-run.
    """
    document = result.document
    if document is None:  # pragma: no cover - quarantined results never reach persistence
        raise RuntimeError(f"document {uuid.value} has no fiscal projection to record")
    return DocumentRecord(
        uuid=uuid,
        contributor_rfc=contributor_rfc,
        perspective=result.perspective,
        tipo=document.tipo,
        version=document.version,
        source_hash=source_hash,
        emisor_rfc=document.emisor_rfc,
        receptor_rfc=document.receptor_rfc,
        moneda=document.moneda,
        first_seen_at=now,
        last_seen_at=now,
        last_run_id=run_id,
        # §8a/fiscal-document-fecha: the date the run filtered on and the date §11 M4's
        # workbook selects its period by, recorded with the projection it belongs to.
        fecha=document.fecha,
    )
