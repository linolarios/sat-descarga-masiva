"""M6-DESKTOP-P1: the WebView sees exactly four methods, and no framework.

pywebview exposes an object's public methods to JavaScript, so the object's public
surface *is* the API. That makes the allowlist a property of this class rather than a
policy someone remembers: ``ping``, ``get_app_state``, ``activate_menu``, ``shutdown``
and nothing else — in particular not the bridge, and not the internal verb
``request_shutdown``.

``shutdown`` is the public name because that is what the page says; the mapping to
``DesktopBridge.request_shutdown`` is this module's one translation, and a spy proves
it really goes through the internal verb rather than around it.

The module imports no GUI or HTTP framework: both transports call this object, which
is only possible while it stays framework-free.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from sat_descarga_masiva.application.ports.desktop import AppCommand, CommandResult
from sat_descarga_masiva.desktop import api as api_module
from sat_descarga_masiva.desktop.api import WebViewApi
from sat_descarga_masiva.desktop.bridge import DesktopBridge


class _RecordingBridge(DesktopBridge):
    """A real bridge that records which verbs were used, without changing behaviour."""

    def __init__(self) -> None:
        super().__init__(_Accepts())
        self.handed: list[tuple[str, str]] = []
        self.shutdowns = 0
        self.reads = 0
        self.activations = 0

    def handle(
        self,
        method: str,
        request_id: str,
        params: dict[str, object] | None = None,  # type: ignore[override]
    ) -> dict[str, object]:
        self.handed.append((method, request_id))
        return super().handle(method, request_id, params)

    def request_shutdown(self, request_id: str, params: object) -> dict[str, object]:  # type: ignore[override]
        self.shutdowns += 1
        return super().request_shutdown(request_id, params)  # type: ignore[arg-type]

    def read_state(self, request_id: str, params: object) -> dict[str, object]:  # type: ignore[override]
        self.reads += 1
        return super().read_state(request_id, params)  # type: ignore[arg-type]

    def activate_menu(self, request_id: str, params: object) -> dict[str, object]:  # type: ignore[override]
        self.activations += 1
        return super().activate_menu(request_id, params)  # type: ignore[arg-type]


class _Accepts:
    def app_state(self) -> object:
        from sat_descarga_masiva.desktop.demo import DEMO_STATE

        return DEMO_STATE

    def execute(self, command: AppCommand) -> CommandResult:
        return CommandResult(accepted=True)


def _api() -> tuple[WebViewApi, _RecordingBridge]:
    bridge = _RecordingBridge()
    return WebViewApi(bridge), bridge


def test_the_public_surface_is_the_six_methods() -> None:
    exposed = {name for name in dir(WebViewApi) if not name.startswith("_")}

    assert exposed == {
        "ping",
        "get_app_state",
        "activate_menu",
        "screen_query",
        "screen_action",
        "get_progress",
        "shutdown",
    }


def test_the_screen_methods_pass_through_with_their_wire_names() -> None:
    api, bridge = _api()

    api.screen_query("r-7", {"screen": "download"})
    api.screen_action("r-8", {"screen": "download", "action": "run"})

    assert bridge.handed == [("screen_query", "r-7"), ("screen_action", "r-8")]


def test_the_internal_shutdown_verb_is_not_public() -> None:
    assert not hasattr(WebViewApi, "request_shutdown")
    assert not hasattr(WebViewApi, "confirm_closed")


def test_the_bridge_is_not_reachable_from_the_page() -> None:
    api, _ = _api()

    assert not hasattr(api, "bridge")


def test_ping_passes_through_with_the_request_id() -> None:
    api, bridge = _api()

    envelope = api.ping("r-1")

    assert envelope["id"] == "r-1"
    assert envelope["result"] == {"pong": True, "state": "open"}
    assert bridge.handed == [("ping", "r-1")]


def test_the_state_read_uses_the_get_app_state_wire_name() -> None:
    api, bridge = _api()

    api.get_app_state("r-2")

    assert bridge.handed == [("get_app_state", "r-2")]
    assert bridge.reads == 1


def test_activation_passes_the_params_through() -> None:
    api, bridge = _api()

    envelope = api.activate_menu("r-3", {"key": "D"})

    assert envelope["result"] == {"action": "deferred", "message": None}
    assert bridge.activations == 1
    assert bridge.handed == [("activate_menu", "r-3")]


def test_activation_of_the_exit_key_is_answered_with_exit() -> None:
    api, bridge = _api()

    assert api.activate_menu("r-4", {"key": "S"})["result"] == {"action": "exit"}
    assert bridge.activations == 1


def test_shutdown_goes_through_the_internal_request_shutdown() -> None:
    api, bridge = _api()

    envelope = api.shutdown("r-5")

    assert envelope["result"] == {"closing": True}
    assert bridge.shutdowns == 1
    assert bridge.handed == [("shutdown", "r-5")]


def test_shutdown_after_confirmation_is_refused() -> None:
    api, bridge = _api()
    bridge.confirm_closed()

    assert api.shutdown("r-6")["error"]["code"] == "BRIDGE_CLOSED"


def test_the_module_imports_no_framework() -> None:
    source = Path(api_module.__file__ or "").read_text(encoding="utf-8")
    tree = ast.parse(source, filename=api_module.__file__ or "<api>")
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)

    forbidden = {"webview", "gi", "http", "socketserver", "socket", "tkinter"}
    assert not [name for name in imported if name.split(".")[0] in forbidden]
    external = [name for name in imported if name.split(".")[0] not in sys.stdlib_module_names]
    assert all(name.startswith("sat_descarga_masiva") for name in external)
