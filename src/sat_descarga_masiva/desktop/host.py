"""The native desktop window: pywebview, a temporary staging root, nothing else.

``webview`` is imported inside ``_import_webview`` rather than at module scope. That
keeps this module importable — and unit-testable against a fake — on a machine with no
GUI stack, which is exactly the machine ``make check`` runs on. ``gui=`` comes from
``select_backend()`` so a Windows target gets WebView2 without a branch here.

**Construction order is the contract** (the same discipline the dev server follows in
the other direction): the bridge is built *before* the window exists, and its close
callback is ``NativeHost._on_close_requested`` — a bound method that resolves
``self._window`` when it is called. Nothing captures a constructor-time window, so
there is no cycle and no half-built object: the bridge needs only a callable, and the
host needs only the toolkit.

Close is a two-step handshake, and both ways in converge:

- the page decides to leave → bridge answers ``exit`` → page calls ``shutdown`` →
  the callback destroys the window;
- a window-manager close skips the request entirely.

Both end in pywebview's ``closed`` event, which confirms the bridge exactly once;
nothing else is allowed to declare the surface closed. Repeated close requests and
repeated event delivery are therefore harmless: the host owns both idempotency points,
and the bridge stays a state machine rather than a referee.

The staging root is a ``TemporaryDirectory`` that outlives ``webview.start()`` and is
removed in the ``with`` block: the files must still exist while the window is open,
and must not exist afterwards.
"""

from __future__ import annotations

import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from sat_descarga_masiva.application.ports.desktop import AppStateProvider
from sat_descarga_masiva.application.ports.desktop_dialogs import DirectoryChoice, DirectoryPick
from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import ScreenProvider
from sat_descarga_masiva.desktop.api import WebViewApi
from sat_descarga_masiva.desktop.bridge import DesktopBridge
from sat_descarga_masiva.desktop.platform_backend import select_backend
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets

__all__ = [
    "ENTRY_DOCUMENT",
    "REMOTE_DEBUGGING_ENV",
    "SURFACE_HEIGHT",
    "SURFACE_WIDTH",
    "WINDOW_TITLE",
    "NativeHost",
    "Surface",
    "create_surface",
    "run",
]

#: The staged entry document the window loads.
ENTRY_DOCUMENT: Final[str] = "index.html"

#: The canonical design surface (M6-DESKTOP-P0); the page scales itself to the window.
SURFACE_WIDTH: Final[int] = 1536
SURFACE_HEIGHT: Final[int] = 1024

WINDOW_TITLE: Final[str] = "SAT-CFDI CONTABILIDAD"

#: Set only by the Windows smoke test. pywebview's Edge backend builds its own
#: ``AdditionalBrowserArguments``, so ``WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`` never
#: reaches WebView2; ``REMOTE_DEBUGGING_PORT`` is the switch it appends
#: ``--remote-debugging-port=`` for. Unset in every normal launch, so a user's window
#: exposes no DevTools endpoint.
REMOTE_DEBUGGING_ENV: Final[str] = "SAT_DESCARGA_REMOTE_DEBUGGING_PORT"


@dataclass
class Surface:
    """A window and the bridge behind it, built but not yet running."""

    window: Any
    bridge: DesktopBridge
    api: WebViewApi


def _import_webview() -> Any:
    """The GUI toolkit, imported where it is used (see the module docstring)."""
    import webview  # noqa: PLC0415

    return webview


def _enable_remote_debugging(toolkit: Any) -> None:
    """Honour the smoke test's debugging port, if it asked for one."""
    port = os.environ.get(REMOTE_DEBUGGING_ENV)
    if not port:
        return
    toolkit.settings["REMOTE_DEBUGGING_PORT"] = int(port)


class NativeHost:
    """Owns the window: creation, destruction, and the toolkit's ``closed`` event.

    Built in one order and one only — bridge first, window later — so the close
    callback can never depend on an object that does not exist yet. ``_window`` stays
    ``None`` until ``open()`` runs, and the callback raises rather than guesses if it
    is invoked before then.
    """

    def __init__(
        self,
        provider: AppStateProvider,
        staged: Path,
        *,
        screens: ScreenProvider | None = None,
        progress: ProgressChannel | None = None,
        webview: Any = None,
        on_open: Callable[[Surface], None] | None = None,
    ) -> None:
        self._staged = staged
        self._on_open = on_open
        self._toolkit = _import_webview() if webview is None else webview
        # The bridge first: it needs only a callable, and it is what the page talks to.
        self._bridge = DesktopBridge(
            provider,
            screens=screens,
            progress=progress,
            on_close_requested=self._on_close_requested,
        )
        self._api = WebViewApi(self._bridge)
        self._window: Any = None
        self._destroyed = False
        self._closed_confirmed = False

    # --- introspection ------------------------------------------------------

    @property
    def bridge(self) -> DesktopBridge:
        return self._bridge

    @property
    def api(self) -> WebViewApi:
        return self._api

    @property
    def window(self) -> Any:
        return self._window

    # --- lifecycle ----------------------------------------------------------

    def open(self) -> Surface:
        """Create the window and subscribe to the toolkit's ``closed`` event."""
        window = self._toolkit.create_window(
            WINDOW_TITLE,
            url=str(self._staged / ENTRY_DOCUMENT),
            js_api=self._api,
            width=SURFACE_WIDTH,
            height=SURFACE_HEIGHT,
        )
        window.events.closed += self._on_closed
        self._window = window
        surface = Surface(window=window, bridge=self._bridge, api=self._api)
        if self._on_open is not None:
            self._on_open(surface)
        return surface

    def start(self) -> None:
        """Run the toolkit's GUI loop until the window closes."""
        _enable_remote_debugging(self._toolkit)
        self._toolkit.start(gui=select_backend())

    def _on_close_requested(self) -> None:
        """The bridge's close callback: resolve the window now, then destroy it once.

        A request before the window exists is a programming error — ignoring it would
        leave a surface that believes it is closing and never does, and letting the
        toolkit raise ``AttributeError`` on ``None`` would say nothing about why.
        """
        if self._window is None:
            raise RuntimeError(
                "closure was requested before the window was created: the host owns the "
                "window, so build it with open() before anything can ask to close it"
            )
        if self._destroyed:
            return
        self._destroyed = True
        self._window.destroy()

    def _on_closed(self) -> None:
        """The toolkit reports the window is gone: confirm once, never twice."""
        if self._closed_confirmed:
            return
        self._closed_confirmed = True
        self._bridge.confirm_closed()


class PywebviewDirectoryChooser:
    """The platform's own folder picker, opened over the host's window (§B5).

    The path never travels to the page: the bridge returns an *answer* to the screen, the
    application keeps the folder, and the configuration form shows only its name. The dialog
    is opened against the window the host already owns, so a modal cannot land behind it.

    ``create_file_dialog`` is answered by the toolkit on its own GUI loop (pywebview marshals
    the call), so this never blocks the loop it runs on. A toolkit that refuses — no window
    yet, a headless session, a platform without the dialog — answers ``UNAVAILABLE``: this is
    a question, not a requirement, and a crash here would take the window down with it.
    """

    def __init__(
        self, window: Any | Callable[[], Any] | None = None, *, webview: Any = None
    ) -> None:
        self._window = window
        self._toolkit = webview
        self._lock = threading.Lock()

    def _resolve_toolkit(self) -> Any:
        with self._lock:
            if self._toolkit is None:
                self._toolkit = _import_webview()
            return self._toolkit

    def _window_now(self) -> Any:
        """The window, resolved late: the provider is built before the host opens one."""
        window = self._window
        return window() if callable(window) else window

    def choose(self, *, purpose: str) -> DirectoryPick:
        window = self._window_now()
        if window is None:
            return DirectoryPick(state=DirectoryChoice.UNAVAILABLE)
        try:
            toolkit = self._resolve_toolkit()
            answer = window.create_file_dialog(
                toolkit.FOLDER_DIALOG, allow_multiple=False, directory=""
            )
        except Exception:  # a dialog that cannot open is an answer, not a failure
            return DirectoryPick(state=DirectoryChoice.UNAVAILABLE)
        if not answer:
            return DirectoryPick(state=DirectoryChoice.CANCELLED)
        chosen = answer[0] if isinstance(answer, (list, tuple)) else answer
        return DirectoryPick(state=DirectoryChoice.CHOSEN, path=str(chosen))


def create_surface(
    provider: AppStateProvider,
    staged: Path,
    *,
    screens: ScreenProvider | None = None,
    progress: ProgressChannel | None = None,
    webview: Any = None,
    on_open: Callable[[Surface], None] | None = None,
) -> Surface:
    """Build the host over an already-staged directory and open its window.

    Split out of ``run`` so the native smoke test can drive the same construction
    without re-implementing it — and so the unit tests can assert the invariants
    (``js_api`` identity, ``url`` inside the staging root, construction order) against
    a fake toolkit.
    """
    return NativeHost(
        provider,
        staged,
        screens=screens,
        progress=progress,
        webview=webview,
        on_open=on_open,
    ).open()


def run(
    provider: AppStateProvider,
    *,
    screens: ScreenProvider | None = None,
    progress: ProgressChannel | None = None,
    webview: Any = None,
    on_open: Callable[[Surface], None] | None = None,
) -> int:
    """Open the native window and block until it is closed."""
    with tempfile.TemporaryDirectory(prefix="sat-desktop-") as staging_root:
        staged = stage_runtime_assets(
            Path(staging_root), transport=TransportConfig.native()
        )
        native_host = NativeHost(
            provider,
            staged,
            screens=screens,
            progress=progress,
            webview=webview,
            on_open=on_open,
        )
        native_host.open()
        native_host.start()
    return 0
