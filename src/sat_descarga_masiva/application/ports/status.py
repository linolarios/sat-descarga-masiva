"""StatusVerificationPolicy — the §6a/live-status-verification seam.

A document's fiscal status is a *SAT observation*, never something the engine presumes. This
port is how the application asks the SAT, for one CFDI, what it currently says. It speaks only
domain types: the SAT's own words (``'Vigente'``, ``'Cancelado'``, the cancellation sub-states)
are mapped to ``FiscalDocumentStatus`` by the adapter behind it, so a raw token never reaches
the application or the domain (§5/§8a/metadata-snapshot-representation).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocumentStatus
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid

__all__ = ["StatusObservation", "StatusQuery", "StatusVerificationPolicy"]


@dataclass(frozen=True)
class StatusQuery:
    """The four facts the SAT's per-UUID consulta needs, taken from the parsed CFDI."""

    uuid: Uuid
    emisor_rfc: Rfc
    receptor_rfc: Rfc
    total: Decimal


@dataclass(frozen=True)
class StatusObservation:
    """What the SAT answered, already in the domain's vocabulary.

    ``source_hash`` identifies the evidence read (the SAT's answer, canonically serialised), so
    an identical answer is the same fact and a different one is a new fact.
    """

    status: FiscalDocumentStatus
    source_hash: str


class StatusVerificationPolicy(Protocol):
    """Ask the SAT for one CFDI's current status.

    Returns ``None`` when no answer could be obtained (transport failure, timeout, malformed
    reply). ``None`` is "no observation": the caller keeps the latest *known* observation and
    never presumes ``VIGENTE``. An implementation must not raise for a bad answer.
    """

    def verify(self, query: StatusQuery) -> StatusObservation | None: ...
