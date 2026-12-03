"""M6-DESKTOP-P1: the bridge is dispatch, lifecycle and one close handshake.

The bridge is where a surface's three failure-prone questions are answered, so all
three are asserted here rather than in a GUI test:

1. **what may be called** — four wire methods, everything else ``UNKNOWN_METHOD``;
2. **what a keypress means** — ``menu_map`` decides, and ``S`` must never reach the
   provider (a spy proves the call count is zero, not that the answer "looks right");
3. **when a window may close** — only ``shutdown`` moves the lifecycle, the close
   callback is claimed exactly once, and a second request is an acknowledgement
   rather than a second teardown.

The suite runs against a **non-demo** provider as well as the demo one: a bridge that
only worked with the demo would not be a bridge, it would be a fixture. The provider
here records calls and can be made to fail, so "the page gets a code, never a
traceback" and "a refusal is a successful answer" are both observable.

The lock's scope is part of the contract: the provider is never called while the
lock is held, so a slow provider cannot block a shutdown and the shutdown callback
cannot deadlock against a read. Two tests drive that directly (a blocking provider,
and a callback that re-enters the bridge).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping

import pytest

from sat_descarga_masiva.application.ports.desktop import (
    AppCommand,
    AppState,
    ClientSummary,
    CommandResult,
    CredentialState,
    CredentialSummary,
)
from sat_descarga_masiva.desktop.bridge import ALLOWED_METHODS, BridgeState, DesktopBridge
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.desktop.menu_map import MENU_COMMANDS


class _StubProvider:
    """A provider that is not the demo: different facts, recorded calls, opt-in faults."""

    def __init__(
        self,
        *,
        state: AppState | None = None,
        accepted: bool = True,
        detail: str | None = None,
        raise_on_state: bool = False,
        raise_on_execute: bool = False,
    ) -> None:
        self._state = state or AppState(
            ready=False,
            detail="sin cliente configurado",
            client=ClientSummary(name="OTRO DESPACHO", rfc="AAA010101AAA"),
            credentials=CredentialSummary(state=CredentialState.NOT_CONFIGURED),
            available_commands=(AppCommand.DOWNLOAD,),
        )
        self._accepted = accepted
        self._detail = detail
        self._raise_on_state = raise_on_state
        self._raise_on_execute = raise_on_execute
        self.state_reads = 0
        self.commands: list[AppCommand] = []

    def app_state(self) -> AppState:
        self.state_reads += 1
        if self._raise_on_state:
            raise RuntimeError("provider exploded with a secret-looking traceback")
        return self._state

    def execute(self, command: AppCommand) -> CommandResult:
        self.commands.append(command)
        if self._raise_on_execute:
            raise RuntimeError("provider exploded with a secret-looking traceback")
        return CommandResult(accepted=self._accepted, detail=self._detail)


@pytest.fixture(params=["demo", "stub"])
def provider(request: pytest.FixtureRequest) -> object:
    """The same bridge suite runs against the demo and against a foreign provider."""
    return DemoAppStateProvider() if request.param == "demo" else _StubProvider()


def _bridge(provider: object, **kwargs: object) -> DesktopBridge:
    return DesktopBridge(provider, **kwargs)  # type: ignore[arg-type]


# --- the allowlist ----------------------------------------------------------


def test_the_allowlist_is_the_seven_wire_methods() -> None:
    assert ALLOWED_METHODS == (
        "ping",
        "get_app_state",
        "activate_menu",
        "screen_query",
        "screen_action",
        "get_progress",
        "shutdown",
    )


def test_both_screen_methods_are_gated_by_the_screen_allowlist(provider: object) -> None:
    """A bridge with no screen provider answers ``UNKNOWN_METHOD``, never a guess.

    ``build_screen_provider()`` returns ``None`` until the real provider exists, so this
    is the state the shipped surface is actually in: the two verbs exist on the wire and
    refuse cleanly, which is what keeps the page's error path honest.
    """
    bridge = _bridge(provider)

    for method, params in (
        ("screen_query", {"screen": "download"}),
        ("screen_action", {"screen": "download", "action": "run"}),
    ):
        envelope = bridge.handle(method, "r-1", params)
        assert envelope["ok"] is False
        assert envelope["error"]["code"] == "UNKNOWN_METHOD"


@pytest.mark.parametrize("screen", ["unknown", "Descargar", "", None, 7])
def test_an_unknown_screen_is_refused_before_the_provider(screen: object, provider: object) -> None:
    envelope = _bridge(provider).handle("screen_query", "r-1", {"screen": screen})

    assert envelope["error"]["code"] == "UNKNOWN_METHOD"


@pytest.mark.parametrize(
    ("screen", "action"),
    [("history", "run"), ("download", "save"), ("download", "delete"), ("verify", "save")],
)
def test_an_action_a_screen_does_not_ship_is_invalid(
    screen: str, action: str, provider: object
) -> None:
    envelope = _bridge(provider).handle(
        "screen_action", "r-1", {"screen": screen, "action": action}
    )

    assert envelope["error"]["code"] == "INVALID_PARAMS"


@pytest.mark.parametrize(
    "params",
    [
        {"screen": "download", "period": {"year": 2026, "month": 13}},
        {"screen": "download", "period": {"year": 2026}},
        {"screen": "download", "period": {"year": "2026", "month": 10}},
        {"screen": "download", "period": [2026, 10]},
        {"screen": "history", "record": ""},
        {"screen": "configure", "action": "save", "values": {"a": 1}},
        {"screen": "configure", "action": "save", "values": ["a"]},
    ],
)
def test_malformed_screen_params_are_invalid(params: dict[str, object], provider: object) -> None:
    method = "screen_action" if "action" in params else "screen_query"

    envelope = _bridge(provider).handle(method, "r-1", params)

    assert envelope["error"]["code"] == "INVALID_PARAMS"


def test_a_closed_bridge_refuses_a_screen_read(provider: object) -> None:
    bridge = _bridge(provider)
    bridge.confirm_closed()

    envelope = bridge.handle("screen_query", "r-1", {"screen": "verify"})

    assert envelope["error"]["code"] == "BRIDGE_CLOSED"


@pytest.mark.parametrize("method", ["exit", "close", "app_state", "execute", "__init__", ""])
def test_anything_outside_the_allowlist_is_unknown(method: str, provider: object) -> None:
    envelope = _bridge(provider).handle(method, "r-1")

    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "UNKNOWN_METHOD"
    assert envelope["id"] == "r-1"


def test_an_unknown_method_never_reaches_the_provider() -> None:
    stub = _StubProvider()

    DesktopBridge(stub).handle("shutdown_all_the_things", "r-1")

    assert stub.state_reads == 0
    assert stub.commands == []


def test_params_that_are_not_a_mapping_are_invalid(provider: object) -> None:
    envelope = _bridge(provider).handle("activate_menu", "r-1", ["not", "a", "mapping"])  # type: ignore[arg-type]

    assert envelope["error"]["code"] == "INVALID_PARAMS"


def test_missing_params_are_tolerated_for_the_read_methods(provider: object) -> None:
    bridge = _bridge(provider)

    assert bridge.handle("ping", "r-1")["ok"] is True
    assert bridge.handle("get_app_state", "r-1")["ok"] is True


# --- reads -----------------------------------------------------------------


def test_ping_reports_liveness_and_the_lifecycle(provider: object) -> None:
    envelope = _bridge(provider).handle("ping", "r-2")

    assert envelope == {
        "id": "r-2",
        "ok": True,
        "result": {"pong": True, "state": "open"},
    }


def test_the_state_read_is_projected_not_passed_through(provider: object) -> None:
    envelope = _bridge(provider).handle("get_app_state", "r-3")

    wire = envelope["result"]
    assert envelope["ok"] is True
    assert set(wire) == {
        "ready",
        "detail",
        "client",
        "credentials",
        "persistence",
        "commands",
    }
    # JSON-plain: a dataclass would raise here.
    assert json.loads(json.dumps(wire)) == wire


def test_a_raising_provider_becomes_a_code_and_no_traceback() -> None:
    bridge = DesktopBridge(_StubProvider(raise_on_state=True))

    envelope = bridge.handle("get_app_state", "r-4")

    serialised = json.dumps(envelope)
    assert envelope["error"]["code"] == "OPERATION_FAILED"
    assert "Traceback" not in serialised
    assert "exploded" not in serialised
    assert "RuntimeError" not in serialised


# --- activations -----------------------------------------------------------


@pytest.mark.parametrize(("key", "command"), sorted(MENU_COMMANDS.items()))
def test_each_key_executes_its_application_command(key: str, command: AppCommand) -> None:
    stub = _StubProvider()

    envelope = DesktopBridge(stub).handle("activate_menu", "r-5", {"key": key})

    assert stub.commands == [command]
    assert envelope["result"] == {"action": "deferred", "message": None}


def test_a_lower_case_key_is_the_same_key() -> None:
    stub = _StubProvider()

    DesktopBridge(stub).handle("activate_menu", "r-5", {"key": "d"})

    assert stub.commands == [AppCommand.DOWNLOAD]


def test_exit_is_answered_without_asking_the_provider() -> None:
    stub = _StubProvider()

    envelope = DesktopBridge(stub).handle("activate_menu", "r-6", {"key": "S"})

    assert envelope["result"] == {"action": "exit"}
    assert stub.commands == []
    assert stub.state_reads == 0


def test_a_refusal_is_a_successful_answer_with_a_reason() -> None:
    stub = _StubProvider(accepted=False, detail="la FIEL no está cargada")

    envelope = DesktopBridge(stub).handle("activate_menu", "r-7", {"key": "D"})

    assert envelope["ok"] is True
    assert envelope["result"] == {"action": "rejected", "message": "la FIEL no está cargada"}


def test_a_raising_provider_on_execute_becomes_a_code_and_no_traceback() -> None:
    bridge = DesktopBridge(_StubProvider(raise_on_execute=True))

    envelope = bridge.handle("activate_menu", "r-8", {"key": "D"})

    serialised = json.dumps(envelope)
    assert envelope["error"]["code"] == "OPERATION_FAILED"
    assert "exploded" not in serialised
    assert "Traceback" not in serialised


@pytest.mark.parametrize("params", [{}, {"key": None}, {"key": "Z"}, {"key": 7}, {"otra": "D"}])
def test_a_malformed_key_is_invalid_params_and_asks_nothing(
    params: Mapping[str, object],
) -> None:
    stub = _StubProvider()

    envelope = DesktopBridge(stub).handle("activate_menu", "r-9", params)

    assert envelope["error"]["code"] == "INVALID_PARAMS"
    assert stub.commands == []


def test_a_deferred_command_never_requests_a_close() -> None:
    closes: list[int] = []
    bridge = DesktopBridge(_StubProvider(), on_close_requested=lambda: closes.append(1))

    bridge.handle("activate_menu", "r-10", {"key": "D"})
    bridge.handle("get_app_state", "r-11")

    assert closes == []
    assert bridge.state is BridgeState.OPEN


# --- the close handshake ---------------------------------------------------


class _Recorder:
    """Counts close requests without doing any teardown."""

    def __init__(self) -> None:
        self.calls = 0
        self.lock = threading.Lock()

    def __call__(self) -> None:
        with self.lock:
            self.calls += 1


def test_a_shutdown_moves_the_lifecycle_and_claims_the_callback() -> None:
    recorder = _Recorder()
    bridge = DesktopBridge(_StubProvider(), on_close_requested=recorder)

    envelope = bridge.handle("shutdown", "r-12", {})

    assert envelope == {"id": "r-12", "ok": True, "result": {"closing": True}}
    assert bridge.state is BridgeState.CLOSING
    assert recorder.calls == 1


def test_a_second_shutdown_acknowledges_instead_of_tearing_down_again() -> None:
    recorder = _Recorder()
    bridge = DesktopBridge(_StubProvider(), on_close_requested=recorder)

    bridge.handle("shutdown", "r-13", {})
    second = bridge.handle("shutdown", "r-14", {})

    assert second["result"] == {"closing": True}
    assert second["ok"] is True
    assert recorder.calls == 1


def test_a_closed_bridge_refuses_every_method_but_ping() -> None:
    bridge = DesktopBridge(_StubProvider())
    bridge.confirm_closed()

    assert bridge.closed is True
    for method, params in (
        ("get_app_state", {}),
        ("activate_menu", {"key": "D"}),
        ("activate_menu", {"key": "S"}),
        ("shutdown", {}),
    ):
        envelope = bridge.handle(method, "r-15", params)
        assert envelope["error"]["code"] == "BRIDGE_CLOSED", method
    assert bridge.handle("ping", "r-16")["result"]["state"] == "closed"


def test_confirmation_is_idempotent() -> None:
    bridge = DesktopBridge(_StubProvider())

    bridge.confirm_closed()
    bridge.confirm_closed()
    bridge.request_shutdown("r-17", {})

    assert bridge.state is BridgeState.CLOSED


def test_a_shutdown_without_a_callback_still_moves_the_lifecycle() -> None:
    # The transport may own the window and need no callback at all.
    bridge = DesktopBridge(_StubProvider())

    assert bridge.handle("shutdown", "r-18", {})["ok"] is True
    assert bridge.state is BridgeState.CLOSING


def test_the_callback_runs_outside_the_lock() -> None:
    # A callback that re-enters the bridge would deadlock if the lock were held.
    bridge: DesktopBridge

    def reentrant() -> None:
        assert bridge.handle("get_app_state", "r-19")["ok"] is True

    bridge = DesktopBridge(_StubProvider(), on_close_requested=reentrant)

    assert bridge.request_shutdown("r-20", {})["ok"] is True


def test_a_blocking_provider_does_not_block_a_shutdown() -> None:
    entered = threading.Event()
    release = threading.Event()

    class _Blocking:
        def app_state(self) -> AppState:
            entered.set()
            release.wait(5)
            return _StubProvider().app_state()

        def execute(self, command: AppCommand) -> CommandResult:
            return CommandResult(accepted=True)

    recorder = _Recorder()
    bridge = DesktopBridge(_Blocking(), on_close_requested=recorder)
    reader = threading.Thread(target=lambda: bridge.handle("get_app_state", "r-21"))
    reader.start()
    assert entered.wait(5)

    # The read is parked inside the provider; the lock must not be held, so this returns.
    assert bridge.request_shutdown("r-22", {})["result"] == {"closing": True}
    release.set()
    reader.join(5)

    assert not reader.is_alive()
    assert recorder.calls == 1


def test_a_mixed_race_claims_the_callback_exactly_once() -> None:
    recorder = _Recorder()
    bridge = DesktopBridge(_StubProvider(), on_close_requested=recorder)
    errors: list[BaseException] = []

    def hammer(method: str, params: Mapping[str, object], rounds: int) -> None:
        try:
            for _ in range(rounds):
                bridge.handle(method, "r-race", params)
        except BaseException as exc:  # pragma: no cover - a failure is the assertion
            errors.append(exc)

    threads = [
        threading.Thread(target=hammer, args=("get_app_state", {}, 50)),
        threading.Thread(target=hammer, args=("activate_menu", {"key": "D"}, 50)),
        threading.Thread(target=hammer, args=("shutdown", {}, 5)),
        threading.Thread(target=hammer, args=("activate_menu", {"key": "P"}, 50)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert errors == []
    assert all(not thread.is_alive() for thread in threads)
    assert recorder.calls == 1
    assert bridge.state is BridgeState.CLOSING
