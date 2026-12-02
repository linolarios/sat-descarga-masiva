"""The methods a WebView may call — and nothing else.

pywebview exposes an object's public methods to JavaScript, so the object's public
surface *is* the API: exactly ``ping``, ``get_app_state``, ``activate_menu``,
``screen_query``, ``screen_action``, ``get_progress`` and ``shutdown``. Everything else
is underscore-private, including the bridge, so a page cannot reach past the allowlist
and the allowlist cannot drift.

The two screen methods are generic (M6-DESKTOP-UI, Δ2): they carry a screen name and an
action, and ``DesktopBridge`` validates both against ``screen_map``'s allowlist. The
public surface therefore stays six methods however many screens the menu grows.

The names are the wire names on purpose. A WebView that called ``request_shutdown``
would be calling an internal verb, so the public name is ``shutdown`` and the
mapping to ``DesktopBridge.request_shutdown`` happens here — the one place that
translates "what the page says" into "what the adapter does".

This module imports no framework. ``webview``, ``http.server`` and GTK belong to the
transports; keeping this file free of them is what lets both transports share it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sat_descarga_masiva.desktop.bridge import DesktopBridge

__all__ = ["WebViewApi"]


class WebViewApi:
    """The public surface of the adapter, as a WebView sees it."""

    def __init__(self, bridge: DesktopBridge) -> None:
        self._bridge = bridge

    def ping(self, request_id: str, params: Mapping[str, object] | None = None) -> dict[str, Any]:
        """Liveness check: the page uses it to prove the backend is really there."""
        return self._bridge.handle("ping", request_id, params)

    def get_app_state(
        self, request_id: str, params: Mapping[str, object] | None = None
    ) -> dict[str, Any]:
        """The read model, projected for the wire."""
        return self._bridge.handle("get_app_state", request_id, params)

    def activate_menu(
        self, request_id: str, params: Mapping[str, object] | None = None
    ) -> dict[str, Any]:
        """One keypress: a command request, or the exit answer the page acts on."""
        return self._bridge.handle("activate_menu", request_id, params)

    def screen_query(
        self, request_id: str, params: Mapping[str, object] | None = None
    ) -> dict[str, Any]:
        """Read one menu screen. The screen name is validated by the bridge."""
        return self._bridge.handle("screen_query", request_id, params)

    def screen_action(
        self, request_id: str, params: Mapping[str, object] | None = None
    ) -> dict[str, Any]:
        """Run one screen's mock operation. Screen and action are validated by the bridge."""
        return self._bridge.handle("screen_action", request_id, params)

    def get_progress(
        self, request_id: str, params: Mapping[str, object] | None = None
    ) -> dict[str, Any]:
        """One snapshot of the running operation: the page polls this while work is live."""
        return self._bridge.handle("get_progress", request_id, params)

    def shutdown(
        self, request_id: str, params: Mapping[str, object] | None = None
    ) -> dict[str, Any]:
        """Ask for the window to close. Public name; internal verb is ``request_shutdown``."""
        return self._bridge.handle("shutdown", request_id, params)
