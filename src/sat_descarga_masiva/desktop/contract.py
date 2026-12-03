"""The wire contract between this adapter and the JavaScript client.

One envelope, four error codes, three projections — and the rule that makes them
worth having: **an application value never reaches JavaScript, and a wire dict
never reaches the application.** ``state_to_wire`` and ``command_result_to_wire``
are the only two doors, so the port can grow a field without a page change and the
page can change shape without a port change.

The four codes are the whole of the transport's error vocabulary
(``UNKNOWN_METHOD``, ``INVALID_PARAMS``, ``OPERATION_FAILED``, ``BRIDGE_CLOSED``).
There is deliberately no fifth for "the application refused": a refusal is a
successful answer (``ok: true``, ``action: "rejected"``) because it is a normal
thing for an application to say. Only a *transport* problem is an error.

``message`` is optional and never carries a traceback or an exception repr: the
envelope crosses into a page, and a page is not an audit log.
"""

from __future__ import annotations

from typing import Any, Final

from sat_descarga_masiva.application.ports.desktop import AppState, CommandResult

__all__ = [
    "ACTION_DEFERRED",
    "ACTION_EXIT",
    "ACTION_REJECTED",
    "BRIDGE_CLOSED",
    "ERROR_CODES",
    "INVALID_PARAMS",
    "OPERATION_FAILED",
    "UNKNOWN_METHOD",
    "command_result_to_wire",
    "exit_to_wire",
    "failure",
    "result",
    "shutdown_to_wire",
    "state_to_wire",
]

# --- the four transport error codes ------------------------------------------

UNKNOWN_METHOD: Final[str] = "UNKNOWN_METHOD"
INVALID_PARAMS: Final[str] = "INVALID_PARAMS"
OPERATION_FAILED: Final[str] = "OPERATION_FAILED"
BRIDGE_CLOSED: Final[str] = "BRIDGE_CLOSED"

ERROR_CODES: Final[tuple[str, ...]] = (
    UNKNOWN_METHOD,
    INVALID_PARAMS,
    OPERATION_FAILED,
    BRIDGE_CLOSED,
)

# --- the three things an activation may answer --------------------------------

#: The command was handed to the application, which has no workflow for it yet (P1).
ACTION_DEFERRED: Final[str] = "deferred"

#: The application declined the command; ``message`` says why, presentation-safely.
ACTION_REJECTED: Final[str] = "rejected"

#: The surface must close the window. Never produced by the application.
ACTION_EXIT: Final[str] = "exit"


def result(request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """A successful envelope. The id always comes back, so a client can pair answers."""
    return {"id": request_id, "ok": True, "result": payload}


def failure(request_id: str, code: str, message: str | None = None) -> dict[str, Any]:
    """An error envelope. ``code`` must be one of the four; anything else is a bug."""
    if code not in ERROR_CODES:
        raise ValueError(f"{code!r} is not a transport error code; the vocabulary is {ERROR_CODES}")
    return {"id": request_id, "ok": False, "error": {"code": code, "message": message}}


def state_to_wire(state: AppState) -> dict[str, Any]:
    """Project the read model for a page: plain JSON, no dataclass, no enum object.

    Every credential fact the page needs to draw an honest strip travels here, and
    nothing else does: a state, an authentication, a date. No key, no password, no
    vault reference and no certificate bytes exist in ``CredentialSummary`` to leak
    (§6/§7). ``readiness`` stays for the surfaces that already read it, derived — never
    a second source of truth.
    """
    client = None
    if state.client is not None:
        client = {
            "name": state.client.name,
            "rfc": state.client.rfc,
            "source": state.client.source.value,
        }
    return {
        "ready": state.ready,
        "detail": state.detail,
        "client": client,
        "credentials": {
            "readiness": state.credentials.readiness.value,
            "state": state.credentials.state.value,
            "authentication": state.credentials.authentication.value,
            "expires_on": state.credentials.expires_on,
            "detail": state.credentials.detail,
        },
        "persistence": state.persistence.value,
        "commands": [command.value for command in state.available_commands],
    }


def command_result_to_wire(command_result: CommandResult) -> dict[str, Any]:
    """Project an answer: accepted means "handed over", never "done"."""
    return {
        "action": ACTION_DEFERRED if command_result.accepted else ACTION_REJECTED,
        "message": command_result.detail,
    }


def exit_to_wire() -> dict[str, Any]:
    """The exit answer: no outcome, because the application was not asked anything."""
    return {"action": ACTION_EXIT}


def shutdown_to_wire() -> dict[str, Any]:
    """The shutdown acknowledgement. Also the answer when a shutdown is already closing."""
    return {"closing": True}
