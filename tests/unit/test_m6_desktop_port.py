"""M6-DESKTOP-P1: the desktop port is an application surface, never a drawing.

A second presentation surface needs state and operations, not widgets. AGENT.md
§4 #6 keeps an adapter thin and §7b keeps copy, layout and keyboard in the
presentation layer, so this port is checked for the *absence* of that vocabulary:
no header text, no menu item, no label, no key binding, no ``exit`` command, no
window lifecycle. What is left is what an engine can honestly answer.

Three properties are structural rather than conventional:

- the dependency set is the standard library, so no adapter gains a reason to import
  the domain in order to draw a value;
- ``AppCommand`` is a closed set of semantic operations whose *values* are wire
  names, never keypresses — a ``"D"`` in this enum would mean the engine knew about
  a keyboard;
- ``AppState`` is frozen and carries ``available_commands`` as a tuple, so state
  handed to a surface cannot be mutated in place by the next caller.

Full ``mypy --strict`` coverage comes from ``make typecheck`` (``files = ["src"]``)
plus the ``_conforms`` assertion each implementation carries (AGENT.md §12); this
module adds the runtime half — ``isinstance`` against the ``runtime_checkable``
protocol — and the resolved-annotation check a stale forward reference would break.
"""

from __future__ import annotations

import ast
import dataclasses
import sys
import typing
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports import desktop as port

_SOURCE = Path(port.__file__ or "").read_text(encoding="utf-8")

_EXPECTED_NAMES = {
    "AppCommand",
    "AppState",
    "AppStateProvider",
    "AuthenticationObserver",
    "ClientSource",
    "ClientSummary",
    "CommandResult",
    "CredentialReadiness",
    "CredentialState",
    "CredentialSummary",
    "PersistenceScope",
    "SatAuthentication",
}

#: Words that would mean a presentation concern leaked into the application.
_FORBIDDEN_DEFINITIONS = (
    "Header",
    "MenuItem",
    "Item",
    "Label",
    "Key",
    "Shortcut",
    "Card",
    "Exit",
    "Window",
    "Theme",
    "Colour",
    "Color",
)


def _defined_names() -> set[str]:
    tree = ast.parse(_SOURCE, filename=port.__file__ or "<port>")
    return {node.name for node in tree.body if isinstance(node, ast.ClassDef | ast.FunctionDef)}


def _state(**overrides: object) -> port.AppState:
    values: dict[str, object] = {
        "ready": True,
        "detail": None,
        "client": port.ClientSummary(name="ACME SA DE CV"),
        "credentials": port.CredentialSummary(state=port.CredentialState.CONFIGURED),
        "available_commands": (port.AppCommand.DOWNLOAD,),
    }
    values.update(overrides)
    return port.AppState(**values)  # type: ignore[arg-type]


def test_the_public_vocabulary_is_exactly_the_agreed_one() -> None:
    assert sorted(port.__all__) == sorted(_EXPECTED_NAMES)


def test_the_port_defines_no_presentation_concept() -> None:
    defined = _defined_names()

    assert defined == _EXPECTED_NAMES
    for forbidden in _FORBIDDEN_DEFINITIONS:
        assert not any(forbidden in name for name in defined), forbidden


def test_the_port_imports_only_the_standard_library() -> None:
    tree = ast.parse(_SOURCE, filename=port.__file__ or "<port>")
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)

    external = [name for name in imported if name.split(".")[0] not in sys.stdlib_module_names]
    assert external == []


def test_the_command_vocabulary_is_semantic_and_closed() -> None:
    values = [command.value for command in port.AppCommand]

    assert values == [
        "download_from_sat",
        "process_period",
        "history_and_status",
        "verify_system",
        "configure",
        "accounts",
    ]
    # A keypress, a label or an exit would all be presentation leaking in.
    for value in values:
        assert len(value) > 1, value
    assert "exit" not in values


def test_the_credential_vocabulary_distinguishes_not_looked_yet() -> None:
    assert [readiness.value for readiness in port.CredentialReadiness] == [
        "ready",
        "not_ready",
        "unknown",
    ]


def test_the_state_is_frozen() -> None:
    state = _state()

    with pytest.raises(dataclasses.FrozenInstanceError):
        state.ready = False  # type: ignore[misc]


def test_the_state_holds_available_commands_as_a_tuple() -> None:
    state = _state(available_commands=(port.AppCommand.DOWNLOAD, port.AppCommand.CONFIGURE))

    assert isinstance(state.available_commands, tuple)
    assert [command.name for command in state.available_commands] == ["DOWNLOAD", "CONFIGURE"]


def test_the_state_fields_are_the_agreed_ones() -> None:
    assert [field.name for field in dataclasses.fields(port.AppState)] == [
        "ready",
        "detail",
        "client",
        "credentials",
        "available_commands",
        "persistence",
    ]
    assert [field.name for field in dataclasses.fields(port.ClientSummary)] == [
        "name",
        "rfc",
        "source",
    ]
    assert [field.name for field in dataclasses.fields(port.CredentialSummary)] == [
        "state",
        "authentication",
        "expires_on",
        "detail",
    ]
    assert [field.name for field in dataclasses.fields(port.CommandResult)] == [
        "accepted",
        "detail",
    ]


def test_the_credential_vocabulary_separates_the_material_from_the_session() -> None:
    """Four facts a surface must never be able to collapse into one "ready" (§7)."""
    assert [state.value for state in port.CredentialState] == [
        "not_configured",
        "configured",
        "certificate_expired",
        "certificate_not_yet_valid",
        "certificate_unavailable",
        "certificate_mismatch",
        "access_error",
        "unknown",
    ]
    assert [authentication.value for authentication in port.SatAuthentication] == [
        "not_attempted",
        "verified",
        "failed",
    ]
    assert [source.value for source in port.ClientSource] == ["profile", "certificate"]
    assert [scope.value for scope in port.PersistenceScope] == ["session", "persisted"]


def test_readiness_is_derived_and_only_a_real_authentication_makes_it_ready() -> None:
    configured = port.CredentialSummary(state=port.CredentialState.CONFIGURED)
    verified = port.CredentialSummary(
        state=port.CredentialState.CONFIGURED,
        authentication=port.SatAuthentication.VERIFIED,
    )
    expired = port.CredentialSummary(state=port.CredentialState.CERTIFICATE_EXPIRED)

    assert configured.readiness is port.CredentialReadiness.UNKNOWN
    assert verified.readiness is port.CredentialReadiness.READY
    assert expired.readiness is port.CredentialReadiness.NOT_READY


def test_a_client_without_an_rfc_says_none_rather_than_empty() -> None:
    # "no RFC configured" and "an empty RFC" are different facts.
    assert port.ClientSummary(name="ACME SA DE CV").rfc is None
    assert port.ClientSummary(name="ACME SA DE CV", rfc="AAA010101AAA").rfc == "AAA010101AAA"


def test_the_annotations_all_resolve() -> None:
    # A forward reference that no longer resolves would make `runtime_checkable`
    # silently check the wrong thing.
    for annotation in (
        port.AppState,
        port.ClientSummary,
        port.CredentialSummary,
        port.CommandResult,
    ):
        assert typing.get_type_hints(annotation)
    assert typing.get_type_hints(port.AppStateProvider.app_state) == {"return": port.AppState}


class _TwoVerbs:
    def app_state(self) -> port.AppState:
        return _state()

    def execute(self, command: port.AppCommand) -> port.CommandResult:
        return port.CommandResult(accepted=True)


class _OneVerb:
    def app_state(self) -> port.AppState:
        return _state()


def test_the_protocol_is_structural_at_runtime() -> None:
    assert isinstance(_TwoVerbs(), port.AppStateProvider)
    assert not isinstance(_OneVerb(), port.AppStateProvider)


def test_the_provider_verbs_are_the_two_agreed_ones() -> None:
    public = {name for name in dir(port.AppStateProvider) if not name.startswith("_")}

    assert public == {"app_state", "execute"}
