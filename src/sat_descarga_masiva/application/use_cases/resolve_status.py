"""ResolveStatusUseCase — Process's status stage (§6a/live-status-verification).

The parser leaves every document ``UNKNOWN`` and §8/posting-eligibility-gate refuses exactly
that, so something must observe the SAT's current status before accounting. This stage asks the
``StatusVerificationPolicy`` once per eligible document and appends the answer as a timestamped
``MetadataSnapshot``; ``ExecuteAccountingUseCase`` then joins the latest snapshot in. It decides
no accounting rule and never presumes a status.

Which documents are asked (bounded, because each one is a rate-limited SAT call):

- only types that can be posted (``I``, ``E``, ``P``) with a UUID, a receptor and a total;
- not one whose latest observation is ``CANCELLED`` (terminal);
- not one whose latest observation is ``VIGENTE`` and younger than ``recheck_after``;
- an ``UNKNOWN`` or missing observation is always asked again.

A policy that returns ``None`` (no answer) appends nothing: the latest *known* observation stays
in force and a failed live check never blocks the run. The recheck window is what also catches a
cancellation after posting (Rule 4.15b), so it is a parameter, not a domain constant.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from sat_descarga_masiva.application.ports.persistence import MetadataSnapshotStore
from sat_descarga_masiva.application.ports.progress import ProgressReporter, UnitProgress
from sat_descarga_masiva.application.ports.services import Clock, Sleeper
from sat_descarga_masiva.application.ports.status import (
    StatusQuery,
    StatusVerificationPolicy,
)
from sat_descarga_masiva.domain.enums.comprobante import TipoComprobante
from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocument, FiscalDocumentStatus
from sat_descarga_masiva.domain.model.metadata_snapshot import MetadataSnapshot
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.fiscal.projection import ProcessedDocument

__all__ = [
    "DEFAULT_RECHECK_AFTER",
    "DEFAULT_THROTTLE",
    "STATUS_STAGE",
    "ResolveStatusUseCase",
    "StatusResult",
]

STATUS_STAGE: Final[str] = "status"
"""The stage name a run records for this step (between ``fiscal`` and ``accounting``)."""

DEFAULT_RECHECK_AFTER: Final[timedelta] = timedelta(days=7)
DEFAULT_THROTTLE: Final[timedelta] = timedelta(milliseconds=500)

_POSTABLE_TYPES: Final[frozenset[str]] = frozenset(
    {TipoComprobante.INGRESO.value, TipoComprobante.EGRESO.value, TipoComprobante.PAGO.value}
)


@dataclass(frozen=True)
class StatusResult:
    """Counters for the stage's report: what was asked, and what came of it."""

    checked: int = 0
    vigente: int = 0
    cancelled: int = 0
    unknown: int = 0
    unanswered: int = 0
    fresh: int = 0


class ResolveStatusUseCase:
    """Observe each eligible document's SAT status and append the snapshot."""

    def __init__(  # noqa: PLR0913 (each collaborator is a real boundary or a tunable)
        self,
        *,
        policy: StatusVerificationPolicy,
        snapshots: MetadataSnapshotStore,
        clock: Clock,
        sleeper: Sleeper,
        progress: ProgressReporter | None = None,
        recheck_after: timedelta = DEFAULT_RECHECK_AFTER,
        throttle: timedelta = DEFAULT_THROTTLE,
    ) -> None:
        self._policy = policy
        self._snapshots = snapshots
        self._clock = clock
        self._sleeper = sleeper
        self._progress = progress
        self._recheck_after = recheck_after
        self._throttle = throttle

    def execute(
        self, documents: Sequence[ProcessedDocument], *, contributor_rfc: Rfc
    ) -> StatusResult:
        pending, fresh = self._pending(documents, contributor_rfc)
        counts = {"vigente": 0, "cancelled": 0, "unknown": 0, "unanswered": 0}
        for index, document in enumerate(pending):
            if index:
                self._sleeper.sleep(self._throttle)
            self._report(index, len(pending))
            counts[self._observe(document, contributor_rfc)] += 1
        self._report(len(pending), len(pending))
        return StatusResult(
            checked=len(pending),
            vigente=counts["vigente"],
            cancelled=counts["cancelled"],
            unknown=counts["unknown"],
            unanswered=counts["unanswered"],
            fresh=fresh,
        )

    def _pending(
        self, documents: Sequence[ProcessedDocument], contributor_rfc: Rfc
    ) -> tuple[list[FiscalDocument], int]:
        pending: list[FiscalDocument] = []
        fresh = 0
        seen: set[str] = set()
        for processed in documents:
            document = processed.document
            if processed.is_quarantined or not _eligible(document) or document is None:
                continue
            assert document.source_uuid is not None  # noqa: S101 - narrowed by _eligible
            if document.source_uuid.value in seen:
                continue
            seen.add(document.source_uuid.value)
            if self._is_settled(document, contributor_rfc):
                fresh += 1
            else:
                pending.append(document)
        return pending, fresh

    def _is_settled(self, document: FiscalDocument, contributor_rfc: Rfc) -> bool:
        assert document.source_uuid is not None  # noqa: S101 - narrowed by the caller
        latest = self._snapshots.latest_for(contributor_rfc, document.source_uuid)
        if latest is None or latest.status is FiscalDocumentStatus.UNKNOWN:
            return False
        if latest.status is FiscalDocumentStatus.CANCELLED:
            return True
        age = _aware(self._clock.now()) - _aware(latest.retrieved_at)
        return age < self._recheck_after

    def _observe(self, document: FiscalDocument, contributor_rfc: Rfc) -> str:
        assert document.source_uuid is not None  # noqa: S101 - narrowed by _eligible
        assert document.receptor_rfc is not None  # noqa: S101 - narrowed by _eligible
        assert document.total is not None  # noqa: S101 - narrowed by _eligible
        observation = self._policy.verify(
            StatusQuery(
                uuid=document.source_uuid,
                emisor_rfc=document.emisor_rfc,
                receptor_rfc=document.receptor_rfc,
                total=document.total.amount,
            )
        )
        if observation is None:
            return "unanswered"
        self._snapshots.append(
            MetadataSnapshot(
                uuid=document.source_uuid,
                contributor_rfc=contributor_rfc,
                status=observation.status,
                retrieved_at=self._clock.now(),
                source_hash=observation.source_hash,
            )
        )
        if observation.status is FiscalDocumentStatus.VIGENTE:
            return "vigente"
        if observation.status is FiscalDocumentStatus.CANCELLED:
            return "cancelled"
        return "unknown"

    def _report(self, completed: int, total: int) -> None:
        if self._progress is not None and total > 0:
            self._progress.units_completed(UnitProgress(completed=completed, total=total))


def _aware(moment: datetime) -> datetime:
    """A naive instant is read as UTC, so a fixed test clock and a stored one compare."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _eligible(document: FiscalDocument | None) -> bool:
    return (
        document is not None
        and document.tipo in _POSTABLE_TYPES
        and document.source_uuid is not None
        and document.receptor_rfc is not None
        and document.total is not None
    )
