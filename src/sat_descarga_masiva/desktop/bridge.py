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

import logging
import threading
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Any, Final

from sat_descarga_masiva.application.ports.desktop import AppStateProvider
from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import (
    ScreenName,
    ScreenProvider,
    ScreenRequestError,
)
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
from sat_descarga_masiva.desktop.screen_contract import (
    progress_to_wire,
    screen_outcome_to_wire,
    screen_view_to_wire,
)
from sat_descarga_masiva.desktop.screen_map import (
    InvalidScreenParamsError,
    UnknownScreenActionError,
    UnknownScreenError,
    action_of,
    chart_values_of,
    period_of,
    record_of,
    screen_of,
    values_of,
    window_of,
)

__all__ = ["ALLOWED_METHODS", "BridgeState", "DesktopBridge"]

#: Where a refused dispatch is *recorded*. The page gets a code and never a traceback; the
#: operator gets method + screen + the exception type, never parameters (which can carry a
#: password) and never a taxpayer document.
_LOGGER = logging.getLogger(__name__)


class BridgeState(StrEnum):
    """The window's lifecycle as the adapter knows it."""

    OPEN = "open"
    CLOSING = "closing"
    CLOSED = "closed"


#: The seven wire methods. Anything else is ``UNKNOWN_METHOD``, never a guess.
#:
#: The two screen methods are *generic* on purpose (M6-DESKTOP-UI, Δ2): one read, one
#: action, with the screen and the action validated against ``screen_map``'s allowlist.
#: ``get_progress`` is the read side of a running operation: a page cannot be called
#: back, so it polls one snapshot of the operation the use case is reporting into.
ALLOWED_METHODS: Final[tuple[str, ...]] = (
    "ping",
    "get_app_state",
    "activate_menu",
    "screen_query",
    "screen_action",
    "get_progress",
    "shutdown",
)

_Handler = Callable[[str, Mapping[str, object]], "dict[str, Any]"]


class DesktopBridge:
    """Dispatch, lifecycle and the close handshake. No framework, no I/O."""

    def __init__(
        self,
        provider: AppStateProvider,
        *,
        screens: ScreenProvider | None = None,
        progress: ProgressChannel | None = None,
        on_close_requested: Callable[[], None] | None = None,
    ) -> None:
        self._provider = provider
        self._screens = screens
        self._progress = progress
        self._on_close_requested = on_close_requested
        self._lock = threading.Lock()
        self._state = BridgeState.OPEN
        self._callback_claimed = False
        self._handlers: dict[str, _Handler] = {
            "ping": self.ping,
            "get_app_state": self.read_state,
            "activate_menu": self.activate_menu,
            "screen_query": self.screen_query,
            "screen_action": self.screen_action,
            "get_progress": self.read_progress,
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

    # --- the wire methods ---------------------------------------------------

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

    # --- the two screen methods (M6-DESKTOP-UI, Δ2) ---------------------------

    def screen_query(  # noqa: PLR0911 (one return per refusal: clearer than a status var)
        self, request_id: str, params: Mapping[str, object]
    ) -> dict[str, Any]:
        """Read one screen, by name, in that screen's own terms.

        Three refusals, all of them *before* a provider is called: an unknown screen is
        ``UNKNOWN_METHOD`` (this surface ships no such screen, which is what a missing
        method would have meant too), a malformed parameter is ``INVALID_PARAMS``, and a
        surface launched without a screen provider answers ``UNKNOWN_METHOD`` rather
        than pretending to have data.
        """
        try:
            screen = screen_of(params.get("screen"))
            period = period_of(params.get("period"))
            record = record_of(params.get("record"))
        except UnknownScreenError:
            return failure(request_id, UNKNOWN_METHOD)
        except InvalidScreenParamsError:
            return failure(request_id, INVALID_PARAMS)
        if self.closed:
            return failure(request_id, BRIDGE_CLOSED)
        if self._screens is None:
            return failure(request_id, UNKNOWN_METHOD)
        try:
            view = self._screens.query(screen, period=period, record=record)
            # Projected inside the guard: serialization is the bridge's own step, and a
            # defect there must not escape as a bare exception the transport reports as a
            # generic failure with nothing logged (P0: `[C]` showed ERROR AL PROCESAR).
            payload = screen_view_to_wire(view)
        except ScreenRequestError:
            return failure(request_id, INVALID_PARAMS)
        except Exception:
            _LOGGER.exception("screen_query failed for screen %s", screen.value)
            return failure(request_id, OPERATION_FAILED)
        return result(request_id, payload)

    def screen_action(  # noqa: PLR0911 (one return per refusal: clearer than a status var)
        self, request_id: str, params: Mapping[str, object]
    ) -> dict[str, Any]:
        """Run the one mock operation a screen ships.

        The action is validated **against the screen it names**: ``save`` is not a
        download, and a request that pairs them is refused here rather than by a
        provider that would have to re-decide what its own screens may do.
        """
        try:
            screen = screen_of(params.get("screen"))
            action = action_of(screen, params.get("action"))
            period = period_of(params.get("period"))
            values = (
                chart_values_of(params.get("values"))
                if screen is ScreenName.ACCOUNTS
                else values_of(params.get("values"))
            )
            window = window_of(params.get("desde"), params.get("hasta"))
        except UnknownScreenError:
            return failure(request_id, UNKNOWN_METHOD)
        except (UnknownScreenActionError, InvalidScreenParamsError):
            return failure(request_id, INVALID_PARAMS)
        if self.closed:
            return failure(request_id, BRIDGE_CLOSED)
        if self._screens is None:
            return failure(request_id, UNKNOWN_METHOD)
        desde, hasta = window if window is not None else (None, None)
        try:
            outcome = self._screens.perform(
                screen, action, period=period, values=values, desde=desde, hasta=hasta
            )
            payload = screen_outcome_to_wire(outcome)
        except ScreenRequestError:
            return failure(request_id, INVALID_PARAMS)
        except Exception:
            _LOGGER.exception(
                "screen_action failed for screen %s action %s", screen.value, action.value
            )
            return failure(request_id, OPERATION_FAILED)
        return result(request_id, payload)

    def read_progress(
        self, request_id: str, params: Mapping[str, object]
    ) -> dict[str, Any]:
        """One snapshot of the running operation, plus its report once it has finished.

        Read-only by construction: the channel exposes no way to start, stop or steer
        an operation, so polling cannot change what the flow does.
        """
        if self.closed:
            return failure(request_id, BRIDGE_CLOSED)
        if self._progress is None:
            return failure(request_id, UNKNOWN_METHOD)
        try:
            snapshot = self._progress.snapshot()
            report = self._progress.report
        except Exception:
            return failure(request_id, OPERATION_FAILED)
        return result(request_id, progress_to_wire(snapshot, report))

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
