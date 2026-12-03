"""M6-DESKTOP-P1: the wire contract is the only door between Python and the page.

Two rules, both structural:

- **no application value reaches JavaScript** — every projection is JSON-plain, so
  ``json.dumps`` succeeds where a frozen dataclass would raise;
- **the transport has four error codes and no more** — a *refusal* is a successful
  answer (``ok: true``, ``action: "rejected"``), because it is a normal thing for an
  application to say. Only a transport problem is an error.

``message`` never carries a traceback or an exception repr: the envelope crosses
into a page, and a page is not an audit log (§7b).
"""

from __future__ import annotations

import json

import pytest

from sat_descarga_masiva.application.ports.desktop import (
    AppCommand,
    AppState,
    ClientSource,
    ClientSummary,
    CommandResult,
    CredentialState,
    CredentialSummary,
    PersistenceScope,
    SatAuthentication,
)
from sat_descarga_masiva.desktop import contract

_STATE = AppState(
    ready=True,
    detail=None,
    client=ClientSummary(name="ACME SA DE CV", rfc=None),
    credentials=CredentialSummary(
        state=CredentialState.CONFIGURED,
        authentication=SatAuthentication.VERIFIED,
        expires_on="2027-11-28",
    ),
    available_commands=(AppCommand.DOWNLOAD, AppCommand.CONFIGURE),
    persistence=PersistenceScope.PERSISTED,
)


def test_the_error_vocabulary_is_the_four_agreed_codes() -> None:
    assert contract.ERROR_CODES == (
        "UNKNOWN_METHOD",
        "INVALID_PARAMS",
        "OPERATION_FAILED",
        "BRIDGE_CLOSED",
    )


def test_a_success_envelope_carries_the_id_and_the_payload() -> None:
    assert contract.result("r-7", {"action": "exit"}) == {
        "id": "r-7",
        "ok": True,
        "result": {"action": "exit"},
    }


def test_an_error_envelope_carries_the_id_and_the_code() -> None:
    envelope = contract.failure("r-8", contract.INVALID_PARAMS)

    assert envelope == {
        "id": "r-8",
        "ok": False,
        "error": {"code": "INVALID_PARAMS", "message": None},
    }


def test_an_error_envelope_refuses_a_fifth_code() -> None:
    with pytest.raises(ValueError, match="transport error code"):
        contract.failure("r-9", "SOMETHING_ELSE")


def test_the_state_projection_is_json_plain() -> None:
    wire = contract.state_to_wire(_STATE)

    # A dataclass or an enum member would make this raise; strings never do.
    assert json.loads(json.dumps(wire)) == wire
    assert wire == {
        "ready": True,
        "detail": None,
        "client": {"name": "ACME SA DE CV", "rfc": None, "source": "profile"},
        "credentials": {
            "readiness": "ready",
            "state": "configured",
            "authentication": "verified",
            "expires_on": "2027-11-28",
            "detail": None,
        },
        "persistence": "persisted",
        "commands": ["download_from_sat", "configure"],
    }


def test_an_absent_client_is_null_not_an_empty_object() -> None:
    wire = contract.state_to_wire(
        AppState(
            ready=False,
            detail="sin cliente configurado",
            client=None,
            credentials=CredentialSummary(state=CredentialState.NOT_CONFIGURED),
            available_commands=(),
        )
    )

    assert wire["client"] is None
    assert wire["commands"] == []
    assert wire["credentials"] == {
        "readiness": "not_ready",
        "state": "not_configured",
        "authentication": "not_attempted",
        "expires_on": None,
        "detail": None,
    }


def test_the_credential_detail_travels_with_the_state() -> None:
    wire = contract.state_to_wire(
        AppState(
            ready=False,
            detail=None,
            client=None,
            credentials=CredentialSummary(
                state=CredentialState.CERTIFICATE_EXPIRED, detail="la FIEL no está cargada"
            ),
            available_commands=(),
        )
    )

    assert wire["credentials"] == {
        "readiness": "not_ready",
        "state": "certificate_expired",
        "authentication": "not_attempted",
        "expires_on": None,
        "detail": "la FIEL no está cargada",
    }


def test_the_wire_carries_no_credential_material() -> None:
    """The page gets facts; a key, a password or a certificate can never cross here."""
    wire = contract.state_to_wire(_STATE)
    serialised = json.dumps(wire)

    for forbidden in ("password", "private", ".cer", ".key", "secret", "vault", "base64"):
        assert forbidden not in serialised


def test_the_client_says_where_its_identity_came_from() -> None:
    assert contract.state_to_wire(_STATE)["client"]["source"] == "profile"
    certificate = contract.state_to_wire(
        AppState(
            ready=True,
            detail=None,
            client=ClientSummary(name="", rfc="AAA010101AAA", source=ClientSource.CERTIFICATE),
            credentials=CredentialSummary(),
            available_commands=(),
        )
    )

    assert certificate["client"] == {
        "name": "",
        "rfc": "AAA010101AAA",
        "source": "certificate",
    }


def test_an_accepted_command_is_deferred_never_done() -> None:
    # P1 has no workflow behind the command; "done" would be an invented outcome.
    assert contract.command_result_to_wire(CommandResult(accepted=True)) == {
        "action": "deferred",
        "message": None,
    }


def test_a_refused_command_carries_its_reason() -> None:
    assert contract.command_result_to_wire(
        CommandResult(accepted=False, detail="la FIEL no está cargada")
    ) == {"action": "rejected", "message": "la FIEL no está cargada"}


def test_exit_is_its_own_answer_with_no_outcome() -> None:
    # Nothing was asked of the application, so there is nothing to report.
    assert contract.exit_to_wire() == {"action": "exit"}


def test_the_shutdown_acknowledgement_is_not_an_action() -> None:
    # `shutdown` is lifecycle, not a menu activation: it has no `action` field at all.
    assert contract.shutdown_to_wire() == {"closing": True}


def test_the_three_actions_are_the_agreed_three() -> None:
    assert {contract.ACTION_DEFERRED, contract.ACTION_REJECTED, contract.ACTION_EXIT} == {
        "deferred",
        "rejected",
        "exit",
    }
    assert "exit" not in {contract.ACTION_DEFERRED, contract.ACTION_REJECTED}


def test_no_application_type_appears_in_a_projection() -> None:
    for wire in (
        contract.state_to_wire(_STATE),
        contract.command_result_to_wire(CommandResult(accepted=True)),
        contract.exit_to_wire(),
        contract.shutdown_to_wire(),
    ):
        serialised = json.dumps(wire)
        assert "AppState" not in serialised
        assert "AppCommand" not in serialised
