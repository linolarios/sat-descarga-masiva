"""Whether this client must file a DIOT — decided from the persisted profile (§9/§7a).

§9 is precise about the source: *"DIOT obligation comes from the client's
`ContributorProfile.obligaciones` (from the CSF, §7a)"*. `ObligacionFiscal` is deliberately opaque
(§7a: "`code` and `description` are carried verbatim, and nothing here knows what any code
means"), so recognition belongs to the consumer — this module — and never to the value object.

Recognition uses two facts and invents neither:

- an explicit ``codes`` set the caller owns (settings, §9's ``files_diot`` confirmation), empty
  by default because no obligation catalog is established here;
- the CSF's own words: the constancia describes the obligation, so a description naming
  *operaciones con terceros* is the profile saying it, not a catalog we made up.

``UNDETERMINED`` is a real answer and the use case treats it as one: a profile with no
obligations, or none on file at all, does not prove the obligation is absent, so no file is
emitted and the run says why (§9).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from sat_descarga_masiva.domain.model.contributor import ContributorProfileRecord, ObligacionFiscal

__all__ = ["DiotObligation", "diot_obligation", "DIOT_DESCRIPTION_MARKER"]

#: The phrase a constancia uses for the DIOT obligation. Matched case-insensitively against the
#: description the CSF states — the profile's own words, never a code we assert.
DIOT_DESCRIPTION_MARKER: Final[str] = "operaciones con terceros"


class DiotObligation(StrEnum):
    """The three answers §9's obligation decision can have."""

    OBLIGATED = "obligated"
    NOT_OBLIGATED = "not_obligated"
    UNDETERMINED = "undetermined"


@dataclass(frozen=True)
class _Recognizers:
    """What counts as the DIOT obligation for one installation."""

    codes: frozenset[str] = frozenset()

    def matches(self, obligation: ObligacionFiscal) -> bool:
        if obligation.code.strip() in self.codes:
            return True
        return DIOT_DESCRIPTION_MARKER in obligation.description.casefold()


def diot_obligation(
    record: ContributorProfileRecord | None, *, codes: frozenset[str] = frozenset()
) -> DiotObligation:
    """Decide the obligation from the persisted profile, or say it is undetermined (§9).

    The order is deliberate: no profile at all is undetermined (nothing was ever confirmed); a
    recognised obligation is obligated; a profile that lists obligations none of which is the
    DIOT is not obligated by the constancia's own account; a profile that lists none at all is
    undetermined, because an empty list is a parse outcome, not a fiscal statement.
    """
    if record is None:
        return DiotObligation.UNDETERMINED
    obligaciones = record.profile.obligaciones
    recognizers = _Recognizers(codes=codes)
    if any(recognizers.matches(obligation) for obligation in obligaciones):
        return DiotObligation.OBLIGATED
    if not obligaciones:
        return DiotObligation.UNDETERMINED
    return DiotObligation.NOT_OBLIGATED
