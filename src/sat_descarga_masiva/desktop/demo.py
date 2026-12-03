"""The demo provider: the P0 mock's facts, and only for a launch that asked for them.

``DemoAppStateProvider`` exists so the approved design can be looked at — and gated
pixel by pixel — without an installation to read. Its taxpayer and its credential are
*fabricated*, and the module says so in one constant so the composition root can say it
out loud on stderr: a window that shows ``ACME SA DE CV`` and ``FIEL: LISTA`` is
showing a drawing, not a fact.

That is also why production never reaches this class: ``build_provider()`` returns the
real read model and ``--demo`` is the only way here (M6-DESKTOP-P2).

``_conforms`` is AGENT.md §12's pattern: mypy proves the structural conformance of
``src`` against the port, so a provider that drifts from it fails ``make check``
rather than at a call site.
"""

from __future__ import annotations

from dataclasses import replace

from sat_descarga_masiva.application.ports.desktop import (
    AppCommand,
    AppState,
    AppStateProvider,
    ClientSource,
    ClientSummary,
    CommandResult,
    CredentialState,
    CredentialSummary,
    PersistenceScope,
    SatAuthentication,
)

__all__ = [
    "DEMO_CLIENT",
    "DEMO_CREDENTIALS",
    "DEMO_STATE",
    "DEMO_WARNING",
    "DemoAppStateProvider",
]

#: The client the P0 mock draws. That mock shows no RFC, so neither does the state.
DEMO_CLIENT = ClientSummary(name="ACME SA DE CV", rfc=None, source=ClientSource.PROFILE)

#: The mock's FIEL strip reads ``LISTA`` with a check mark, so the demo claims a
#: *verified* authentication. Nothing authenticated; this is the drawing's claim, and it
#: is confined to this module precisely so no real provider can borrow it.
DEMO_CREDENTIALS = CredentialSummary(
    state=CredentialState.CONFIGURED,
    authentication=SatAuthentication.VERIFIED,
)

#: Every command, in the order the surface presents them.
DEMO_STATE = AppState(
    ready=True,
    detail=None,
    client=DEMO_CLIENT,
    credentials=DEMO_CREDENTIALS,
    available_commands=tuple(AppCommand),
    persistence=PersistenceScope.SESSION,
)

DEMO_WARNING = (
    "desktop: demo provider — the taxpayer and the FIEL status on this screen are "
    "fabricated so the design can be seen without an installation; the flows behind the "
    "menu still run for real over the committed demo package"
)


class DemoAppStateProvider:
    """A provider whose answers are the demo's facts, not an engine's.

    Immutable by construction: the state is a frozen value and every read hands out
    a fresh equal instance, so a surface that stashes one cannot be surprised by a
    later read mutating it.
    """

    def __init__(self, state: AppState = DEMO_STATE) -> None:
        self._state = state

    def app_state(self) -> AppState:
        return replace(self._state)

    def execute(self, command: AppCommand) -> CommandResult:
        if command not in self._state.available_commands:
            # Spanish: this refusal is painted on the status line, not logged.
            return CommandResult(accepted=False, detail="COMANDO NO DISPONIBLE")
        return CommandResult(accepted=True)


#: mypy's half of the conformance proof; the runtime half is a unit test.
_conforms: AppStateProvider = DemoAppStateProvider()
