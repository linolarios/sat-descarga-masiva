"""The P1 provider: a fixed, honest snapshot of the P0 mock's state.

There is no SAT, no credential and no accounting wiring in M6-DESKTOP-P1, so the
surface is given a read model that is *true about the demo* rather than a fake
backend: the client name the mock shows, a credential reported ready because the
mock shows ``LISTA``, and every command available because the mock offers every
command. ``execute`` accepts and says nothing more — the wire answer is
``deferred``, not "done", precisely because nothing happens yet.

A window that looks real but does nothing must say so out loud, so the composition
root prints ``DEMO_WARNING`` on stderr in both modes.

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
    ClientSummary,
    CommandResult,
    CredentialReadiness,
    CredentialSummary,
)

__all__ = [
    "DEMO_CLIENT",
    "DEMO_CREDENTIALS",
    "DEMO_STATE",
    "DEMO_WARNING",
    "DemoAppStateProvider",
]

#: The client the P0 mock shows. That mock shows no RFC, so neither does the state.
DEMO_CLIENT = ClientSummary(name="ACME SA DE CV", rfc=None)

#: The mock's FIEL strip reads ``LISTA``, so the demo reports a ready credential.
DEMO_CREDENTIALS = CredentialSummary(readiness=CredentialReadiness.READY)

#: Every command, in the order the surface presents them.
DEMO_STATE = AppState(
    ready=True,
    detail=None,
    client=DEMO_CLIENT,
    credentials=DEMO_CREDENTIALS,
    available_commands=tuple(AppCommand),
)

DEMO_WARNING = (
    "desktop: demo provider — this window shows the M6-DESKTOP-P1 surface with no SAT, "
    "credential or accounting wiring; nothing is downloaded, processed or posted"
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
            return CommandResult(accepted=False, detail="command not available")
        return CommandResult(accepted=True)


#: mypy's half of the conformance proof; the runtime half is a unit test.
_conforms: AppStateProvider = DemoAppStateProvider()
