"""The transport-agnostic command bridge behind every desktop surface.

``DesktopBridge`` owns the one piece of state a surface must never guess: whether
the window is still live. Three states and one lock, with a single rule about
scope — **the application is never called while the lock is held** — which is what
keeps a slow provider from blocking a shutdown and a shutdown from deadlocking a
read.

The close handshake is claimed exactly once. ``request_shutdown`` moves ``OPEN`` to
``CLOSING`` under the lock, records that the callback was claimed, and calls the
injected callback *outside* it; ``confirm_closed`` moves to ``CLOSED`` when the
transport reports the window is really gone. A second shutdown while ``CLOSING``
answers ``{"closing": true}`` without calling the callback again, and any call after
``CLOSED`` answers ``BRIDGE_CLOSED`` — the adapter must not be able to start a
second teardown, nor pretend it can still serve.

Exit is decided *before* the provider is consulted (``menu_map``): ``S`` answers
``{"action": "exit"}`` and the application is never asked to close a window. That
ordering is the adapter's contract with the page, and it is why ``activate_menu`` is
the only method that can produce an exit answer.

The bridge is framework-free on purpose: no ``webview``, no ``http.server``, no GTK.
Both transports call it, so it can be tested with neither, and the exit chain has a
unit test instead of a GUI test.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Any, Final

from sat_descarga_masiva.application.ports.desktop import AppStateProvider
from sat_descarga_masiva.desktop.contract import (
    BRIDGE_CLOSED,
    INVALID_PARAMS,
    OPERATION_FAILED,
    UNKNOWN_METHOD,
    command_result_to_wire,
    exit_to_wire,
    failure,
    result,
    shutdown_to_wire,
    state_to_wire,
)
from sat_descarga_masiva.desktop.menu_map import (
    CommandRequest,
    ExitRequest,
    UnknownMenuKeyError,
    decide,
)

__all__ = ["ALLOWED_METHODS", "BridgeState", "DesktopBridge"]


class BridgeState(StrEnum):
    """The window's lifecycle as the adapter knows it."""

    OPEN = "open"
    CLOSING = "closing"
    CLOSED = "closed"


#: The four wire methods. Anything else is ``UNKNOWN_METHOD``, never a guess.
ALLOWED_METHODS: Final[tuple[str, ...]] = (
    "ping",
    "get_app_state",
    "activate_menu",
    "shutdown",
)

_Handler = Callable[[str, Mapping[str, object]], "dict[str, Any]"]


class DesktopBridge:
    """Dispatch, lifecycle and the close handshake. No framework, no I/O."""

    def __init__(
        self,
        provider: AppStateProvider,
        *,
        on_close_requested: Callable[[], None] | None = None,
    ) -> None:
        self._provider = provider
        self._on_close_requested = on_close_requested
        self._lock = threading.Lock()
        self._state = BridgeState.OPEN
        self._callback_claimed = False
        self._handlers: dict[str, _Handler] = {
            "ping": self.ping,
            "get_app_state": self.read_state,
            "activate_menu": self.activate_menu,
            "shutdown": self.request_shutdown,
        }

    # --- lifecycle ----------------------------------------------------------

    @property
    def state(self) -> BridgeState:
        with self._lock:
            return self._state

    @property
    def closed(self) -> bool:
        """Read without the lock: one attribute assignment is atomic, and a poll from
        a test or a teardown path must not block on a join in progress."""
        return self._state is BridgeState.CLOSED

    def confirm_closed(self) -> None:
        """The transport reports the surface is gone. Idempotent."""
        with self._lock:
            self._state = BridgeState.CLOSED

    # --- dispatch -----------------------------------------------------------

    def handle(
        self,
        method: str,
        request_id: str,
        params: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        """Route one wire call. The allowlist is here, not in the transports."""
        handler = self._handlers.get(method)
        if handler is None:
            return failure(request_id, UNKNOWN_METHOD)
        if params is not None and not isinstance(params, Mapping):
            return failure(request_id, INVALID_PARAMS)
        return handler(request_id, {} if params is None else params)

    # --- the four methods ---------------------------------------------------

    def ping(self, request_id: str, params: Mapping[str, object]) -> dict[str, Any]:
        """Liveness plus the lifecycle state, so a client can tell *why* a call failed."""
        return result(request_id, {"pong": True, "state": self.state.value})

    def read_state(self, request_id: str, params: Mapping[str, object]) -> dict[str, Any]:
        if self.closed:
            return failure(request_id, BRIDGE_CLOSED)
        try:
            state = self._provider.app_state()
        except Exception:
            # A raising provider is a defect in the provider; the page gets a code and
            # never a traceback — a surface is not an audit log (§7b).
            return failure(request_id, OPERATION_FAILED)
        return result(request_id, state_to_wire(state))

    def activate_menu(self, request_id: str, params: Mapping[str, object]) -> dict[str, Any]:
        try:
            decision = decide(params.get("key"))
        except UnknownMenuKeyError:
            return failure(request_id, INVALID_PARAMS)
        if self.closed:
            return failure(request_id, BRIDGE_CLOSED)
        if isinstance(decision, ExitRequest):
            # The application is never asked to close a window.
            return result(request_id, exit_to_wire())
        return self._execute(request_id, decision)

    def request_shutdown(self, request_id: str, params: Mapping[str, object]) -> dict[str, Any]:
        """Ask the transport to close the surface. Idempotent, callback claimed once."""
        fire = False
        with self._lock:
            if self._state is BridgeState.CLOSED:
                return failure(request_id, BRIDGE_CLOSED)
            if self._state is BridgeState.OPEN:
                self._state = BridgeState.CLOSING
                fire = not self._callback_claimed
                self._callback_claimed = True
        if fire and self._on_close_requested is not None:
            # Outside the lock: the transport may join a thread, stop a server or
            # destroy a window, and none of that may happen while a read is blocked.
            self._on_close_requested()
        return result(request_id, shutdown_to_wire())

    # --- internals ----------------------------------------------------------

    def _execute(self, request_id: str, decision: CommandRequest) -> dict[str, Any]:
        try:
            command_result = self._provider.execute(decision.command)
        except Exception:
            return failure(request_id, OPERATION_FAILED)
        return result(request_id, command_result_to_wire(command_result))
