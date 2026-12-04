"""The months a taxpayer's retained evidence stands for, read from its §6 manifests (§6, §7).

The download screen has to name the months it may ask the SAT for, and the process screen has
to name the months it can actually process. Both answers start from the same durable fact: what
this taxpayer's folder holds. A package is filed under the §6 manifest that describes the
request which produced it, and that manifest carries the ``query.date_range`` the evidence
answers — so the month is *recorded*, not guessed from a filename, a folder name or the
documents' own dates.

Why the manifest and not the XMLs' ``Fecha``: reading every extracted document's header to draw
a dropdown would be a filesystem scan per screen render, and it would answer a different
question ("which months do the documents inside state?") than the one the screen asks ("which
months does this installation hold evidence for?"). The fiscal stage answers the first question
for itself, on the documents it is about to book (``fiscal/period.py``).

A manifest that cannot be read is skipped rather than raised: one unreadable sidecar must not
take the whole screen down, and the month it would have named is not one this installation can
prove it holds.
"""

from __future__ import annotations

import json
from pathlib import Path

from sat_descarga_masiva.fiscal.period import fiscal_month
from sat_descarga_masiva.infrastructure.source.codec import manifest_from_dict

__all__ = ["evidence_months"]

#: The raw folder's sidecar suffix: ``<sha256>.manifest.json`` beside ``<sha256>.zip``.
_RAW = "raw"


def evidence_months(source: Path) -> tuple[str, ...]:
    """The ``YYYY-MM`` months this taxpayer's retained packages were requested for."""
    raw = source / _RAW
    try:
        sidecars = sorted(raw.glob("*.manifest.json"))
    except OSError:  # an unreadable folder holds nothing this launch can prove
        return ()
    months: set[str] = set()
    for sidecar in sidecars:
        month = _month_of(sidecar)
        if month is not None:
            months.add(month)
    return tuple(sorted(months, reverse=True))


def _month_of(sidecar: Path) -> str | None:
    """The month one manifest's query range starts in, or ``None`` when it does not say."""
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        manifest = manifest_from_dict(payload)
    except (KeyError, TypeError, ValueError):
        return None
    return fiscal_month(manifest.query.date_range.start.date())
