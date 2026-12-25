"""M6-DESKTOP-P1: the demo provider tells the truth about the demo.

There is no SAT, credential or accounting wiring in P1, so the read model is the
P0 mock's own facts — the client name the page prints, the credential readiness its
FIEL strip claims, every command its menu offers — rather than an invented backend.
``execute`` accepts and says no more: the wire answer is ``deferred``, and the demo
must not be able to claim an outcome it never produced.

The demo also carries no credential-shaped field at all: no password, no ``.cer``,
no ``.key``, no token. A surface cannot leak what it was never given (§6).

``_conforms`` is AGENT.md §12's pattern — mypy proves structural conformance of
``src`` against the port, so a provider that drifts fails ``make check`` rather than
at the call site in a test.
"""

from __future__ import annotations

import dataclasses
import inspect

import pytest

from sat_descarga_masiva.application.ports.desktop import (
    AppCommand,
    AppStateProvider,
    CredentialReadiness,
)
from sat_descarga_masiva.desktop import demo

_FORBIDDEN_FIELD_TOKENS = ("password", "cer", "key", "token", "secret", "pin")


def test_the_demo_is_a_provider_by_structure() -> None:
    assert isinstance(demo.DemoAppStateProvider(), AppStateProvider)


def test_the_module_proves_conformance_for_mypy() -> None:
    # The attribute exists so `make typecheck` fails if the demo drifts from the port.
    assert isinstance(demo._conforms, AppStateProvider)


def test_the_state_mirrors_the_p0_mock() -> None:
    state = demo.DemoAppStateProvider().app_state()

    assert state.ready is True
    assert state.detail is None
    assert state.client is not None
    assert state.client.name == "ACME SA DE CV"
    assert state.credentials.readiness is CredentialReadiness.READY


def test_the_mock_shows_no_rfc_so_the_state_says_none() -> None:
    # The strip prints "Cliente:" and a name; inventing an RFC would be a false fact.
    state = demo.DemoAppStateProvider().app_state()

    assert state.client is not None
    assert state.client.rfc is None


def test_every_menu_command_is_available_in_the_mocks_order() -> None:
    state = demo.DemoAppStateProvider().app_state()

    assert state.available_commands == (
        AppCommand.DOWNLOAD,
        AppCommand.PROCESS_PERIOD,
        AppCommand.HISTORY,
        AppCommand.VERIFY_SYSTEM,
        AppCommand.CONFIGURE,
        AppCommand.ACCOUNTS,
    )


def test_the_state_carries_no_credential_material() -> None:
    state = demo.DemoAppStateProvider().app_state()
    names = " ".join(
        field.name
        for value in (state.client, state.credentials, state)
        if value is not None
        for field in dataclasses.fields(value)
    ).lower()

    for token in _FORBIDDEN_FIELD_TOKENS:
        assert token not in names, token


def test_each_read_hands_out_a_fresh_equal_value() -> None:
    provider = demo.DemoAppStateProvider()

    first = provider.app_state()
    second = provider.app_state()

    assert first == second
    assert first is not second


def test_a_read_cannot_be_mutated_by_the_caller() -> None:
    state = demo.DemoAppStateProvider().app_state()

    with pytest.raises(dataclasses.FrozenInstanceError):
        state.ready = False  # type: ignore[misc]


@pytest.mark.parametrize("command", list(AppCommand))
def test_every_available_command_is_accepted(command: AppCommand) -> None:
    result = demo.DemoAppStateProvider().execute(command)

    assert result.accepted is True
    assert result.detail is None


def test_an_unavailable_command_is_refused_with_a_reason() -> None:
    state = dataclasses.replace(demo.DEMO_STATE, available_commands=(AppCommand.DOWNLOAD,))
    provider = demo.DemoAppStateProvider(state)

    result = provider.execute(AppCommand.CONFIGURE)

    assert result.accepted is False
    assert result.detail is not None


def test_the_provider_touches_no_io() -> None:
    # No file, no network, no clock: the P1 surface must run with the machine offline.
    source = inspect.getsource(demo)

    for token in ("open(", "requests", "socket", "datetime", "time.", "subprocess"):
        assert token not in source, token


def test_the_demo_warning_says_the_header_is_a_drawing() -> None:
    # A window that shows a fabricated taxpayer must say so out loud.
    assert "demo provider" in demo.DEMO_WARNING
    assert "fabricated" in demo.DEMO_WARNING
    # …and it must not deny the work the menu now really does (M6-DESKTOP-P2).
    assert "processed" not in demo.DEMO_WARNING
    assert "posted" not in demo.DEMO_WARNING
