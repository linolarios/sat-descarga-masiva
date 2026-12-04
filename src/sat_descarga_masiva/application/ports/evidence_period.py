"""The fiscal month a document's own bytes state (§7, §8a/fiscal-document-fecha).

A Process run names one accounting period, and the period has to decide which documents the
run books. Something therefore has to read a date off each artifact *before* the fiscal stage
parses it, and that something is this port.

Why a port and not a call into ``fiscal/``: the reader needs the artifact's bytes, and the
bytes arrive through an ``ExtractedXmlReader``. Keeping the date read behind a port lets the
application layer ask the question without knowing whether the answer comes from XML, from a
stored projection, or from a double in a test — the same shape as every other boundary in
this layer.

The contract has three clauses, and each is a decision:

- **The month is the header ``Fecha``**, the calendar date §8a/fiscal-document-fecha dates a
  journal entry by. A REP's per-payment ``FechaPago`` never moves it (§8a rule 4.5).
- **``None`` means "this document states no readable date"**, never "some other month". The
  caller keeps such a document in the run and counts it, because an undatable CFDI is a
  review case downstream (§8/posting-eligibility-gate) — a filter that dropped it would
  quietly erase the evidence a reviewer needs.
- **The answer is ``YYYY-MM``**, the period's own shape, so no caller has to do date math to
  compare them.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

__all__ = ["EvidenceMonthReader"]


@runtime_checkable
class EvidenceMonthReader(Protocol):
    """A document's fiscal month, from its bytes, or ``None`` when it has none."""

    def fiscal_month(self, data: bytes) -> str | None: ...
