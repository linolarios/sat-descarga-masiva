"""GenerateDiotUseCase — §9's monthly DIOT draft, gated before it is ever a file.

The sequence is §9 read literally:

1. **the obligation decides whether there is work at all.** It comes from the persisted
   `ContributorProfile` (§7a), never from the layout profile: an installation that has no
   confirmed profile has not established that this client files a DIOT, and no file is
   invented to cover the uncertainty;
2. **the draft is projected from the ledger's RECIBIDO facts**, not from XML (§9);
3. **the layout gate runs before anything is written.** A value the active `DiotLayoutProfile`
   cannot represent — including "this layout is not verified" — means *no file*, with the
   reasons returned for review (§9);
4. **only then** the text is rendered and stored under §9's name.

Nothing here re-derives a tax fact or relocates an adjustment between periods: §9's
prior-period treatment is unresolved, so a credit note stays in its own month.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from sat_descarga_masiva.application.ports.ledger_query import LedgerQuery
from sat_descarga_masiva.application.ports.output import OutputSink
from sat_descarga_masiva.diot.layout import DiotLayoutProfile
from sat_descarga_masiva.diot.obligation import DiotObligation
from sat_descarga_masiva.diot.projection import DiotProjection, project_month
from sat_descarga_masiva.diot.render import refusals, serialize
from sat_descarga_masiva.diot.validation import DiotFindingCode
from sat_descarga_masiva.domain.model.finding import Finding
from sat_descarga_masiva.domain.model.value_objects import Period, Rfc

__all__ = ["DiotOutcome", "DiotResult", "GenerateDiotUseCase"]


class DiotOutcome(StrEnum):
    """What the run concluded about this client-month — five distinct answers, never one (§9).

    §9 requires the tool *not* to confuse "there was nothing to declare" with "this client does
    not file a DIOT", with "nobody established the obligation", with "the draft was refused".
    Each gets its own value, and only ``FILE_WRITTEN`` means a file exists.
    """

    FILE_WRITTEN = "file_written"
    NO_OPERATIONS = "no_operations"
    NOT_OBLIGATED = "not_obligated"
    OBLIGATION_UNDETERMINED = "obligation_undetermined"
    REFUSED = "refused"
    NOT_CONFIGURED = "not_configured"


@dataclass(frozen=True)
class DiotResult:
    """The draft, why it was not written (if it was not), and the name it landed under."""

    projection: DiotProjection
    obligation: DiotObligation
    refusals: tuple[Finding, ...] = ()
    written_as: str | None = None
    outcome: DiotOutcome = DiotOutcome.REFUSED

    @property
    def emitted(self) -> bool:
        """A file exists exactly when the gate let one through (§9)."""
        return self.written_as is not None

    @property
    def findings(self) -> tuple[Finding, ...]:
        """Everything the run has to say, once each: the draft's notes plus the gate's refusals.

        A refusal that *is* a draft finding (an unclassifiable base, an IEPS receipt, a posting
        with no vendor, a reconciliation mismatch) is promoted into the gate's answer as well, and
        a reader should see it once.
        """
        return tuple(dict.fromkeys((*self.projection.findings, *self.refusals)))


class GenerateDiotUseCase:
    """Produce one client-month's DIOT draft, or refuse to produce a file for it."""

    def __init__(
        self,
        *,
        ledger: LedgerQuery,
        profile: DiotLayoutProfile,
        sink: OutputSink | None = None,
        obligation: Callable[[Rfc], DiotObligation] | None = None,
    ) -> None:
        self._ledger = ledger
        self._profile = profile
        self._sink = sink
        self._obligation = obligation

    def execute(self, *, client_rfc: Rfc, period: str) -> DiotResult:
        """Project the month, gate it, and write only what the gate allowed."""
        validated = Period(period).value
        obligation = self._resolve_obligation(client_rfc)
        projection = project_month(
            period=validated,
            client_rfc=client_rfc,
            entries=self._ledger.entries_for(client_rfc, validated),
            documents=self._ledger.documents_for(client_rfc),
        )
        if obligation is not DiotObligation.OBLIGATED:
            return DiotResult(
                projection=projection,
                obligation=obligation,
                refusals=(_obligation_finding(obligation, validated),),
                outcome=_obligation_outcome(obligation),
            )
        if projection.is_empty:
            # "Sin operaciones" is a platform-level declaration, not a data row: no 54-field
            # zero row is manufactured, and no zero-byte file is written to stand in for it.
            return DiotResult(
                projection=projection,
                obligation=obligation,
                refusals=(_sin_operaciones_finding(validated),),
                outcome=DiotOutcome.NO_OPERATIONS,
            )
        blocking = refusals(projection=projection, profile=self._profile)
        if blocking:
            return DiotResult(
                projection=projection,
                obligation=obligation,
                refusals=blocking,
                outcome=DiotOutcome.REFUSED,
            )
        if self._sink is None:
            return DiotResult(
                projection=projection,
                obligation=obligation,
                outcome=DiotOutcome.NOT_CONFIGURED,
            )
        content = serialize(projection=projection, profile=self._profile)
        return DiotResult(
            projection=projection,
            obligation=obligation,
            written_as=self._sink.store(projection.file_name, content),
            outcome=DiotOutcome.FILE_WRITTEN,
        )

    def _resolve_obligation(self, client_rfc: Rfc) -> DiotObligation:
        """The obligation as §9 sources it; unwired means undetermined, never assumed."""
        if self._obligation is None:
            return DiotObligation.UNDETERMINED
        return self._obligation(client_rfc)


def _obligation_outcome(obligation: DiotObligation) -> DiotOutcome:
    """The outcome an obligation state implies: never, in either case, a file."""
    if obligation is DiotObligation.NOT_OBLIGATED:
        return DiotOutcome.NOT_OBLIGATED
    return DiotOutcome.OBLIGATION_UNDETERMINED


def _sin_operaciones_finding(period: str) -> Finding:
    """The one thing to say about an obligated month with nothing to declare (§9)."""
    return Finding(
        code=DiotFindingCode.SIN_OPERACIONES.value,
        subject=period,
        detail=(
            "the client is obligated to file a DIOT and has no reportable operations this"
            " period: 'sin operaciones' is declared through the SAT platform, so no .txt is"
            " generated and no zero row is invented"
        ),
    )


def _obligation_finding(obligation: DiotObligation, period: str) -> Finding:
    """Why no draft was produced, in §9's own terms."""
    if obligation is DiotObligation.NOT_OBLIGATED:
        return Finding(
            code=DiotFindingCode.NOT_OBLIGATED.value,
            subject=period,
            detail=(
                "the persisted contributor profile lists obligations and none of them is the"
                " DIOT, so §9 requires no draft for this period"
            ),
        )
    return Finding(
        code=DiotFindingCode.OBLIGATION_UNDETERMINED.value,
        subject=period,
        detail=(
            "no confirmed contributor profile establishes a DIOT obligation (or none is on"
            " file), so no file is emitted (§9/§7a)"
        ),
    )
