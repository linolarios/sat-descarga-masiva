"""M6-DESKTOP-P1: the native window, for real — the opt-in tier.

`desktop_native` is excluded from `make check` because it needs a display server and a
GTK/WebKit stack; it is the tier that proves the *native* transport actually works,
which the fake toolkit cannot. It is deliberately functional, not visual: the pixel
gate belongs to the browser tier, where the renderer is the same one every run.

What only this test can show:

- GTK + WebKit2 open a window on the staged page (so the font, CSS and scripts load
  from the staging root, not from the repo);
- pywebview really injects the four-method API, because the *page* reports
  ``data-sat-bridge="ready"`` only after a successful ``get_app_state`` round trip;
- the exit answer and the shutdown request destroy the window and leave the bridge
  ``CLOSED`` with no lingering threads.

Environment: pywebview from the ``desktop`` extra, and PyGObject/WebKit2 from the
system (``PYTHONPATH=/usr/lib/python3/dist-packages``), which is how this machine
provides them. Both absences skip with the exact fix rather than failing.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from pathlib import Path

import pytest

from sat_descarga_masiva.desktop import host
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.desktop.platform_backend import select_backend
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets

pytestmark = pytest.mark.desktop_native


def _require_environment() -> object:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("no display server: set DISPLAY (or run under Xvfb) for the native tier")
    if importlib.util.find_spec("webview") is None:
        pytest.skip("pywebview is not installed: `.venv/bin/uv sync --extra desktop`")
    try:
        __import__("gi")
    except ImportError:
        pytest.skip(
            "PyGObject is not importable: run with "
            "PYTHONPATH=/usr/lib/python3/dist-packages (system GTK/WebKit bindings)"
        )
    import webview

    return webview


def test_the_native_window_serves_the_surface_and_closes_cleanly(tmp_path: Path) -> None:
    webview = _require_environment()
    staged = stage_runtime_assets(tmp_path / "staged", transport=TransportConfig.native())
    surface = host.create_surface(DemoAppStateProvider(), staged, webview=webview)
    loaded = threading.Event()
    surface.window.events.loaded += loaded.set
    observed: dict[str, object] = {}

    def drive() -> None:
        assert loaded.wait(20), "the page never finished loading"
        observed["title"] = surface.window.evaluate_js("document.title")
        observed["bridge"] = surface.window.evaluate_js(
            "document.documentElement.getAttribute('data-sat-bridge')"
        )
        observed["mode"] = surface.window.evaluate_js(
            "document.documentElement.getAttribute('data-sat-mode')"
        )
        observed["status"] = surface.window.evaluate_js(
            "document.querySelector('.status-label').textContent"
        )
        observed["deferred"] = surface.api.activate_menu("r-1", {"key": "D"})["result"]
        observed["exit"] = surface.api.activate_menu("r-2", {"key": "S"})["result"]
        observed["shutdown"] = surface.api.shutdown("r-3", {})["result"]

    webview.start(drive, gui=select_backend())

    assert observed["title"] == "SAT-CFDI CONTABILIDAD"
    # The page only reports ready after a real get_app_state round trip through the API.
    assert observed["bridge"] == "ready"
    assert observed["mode"] == "pywebview"
    assert observed["status"] == "SISTEMA LISTO"
    assert observed["deferred"] == {"action": "deferred", "message": None}
    assert observed["exit"] == {"action": "exit"}
    assert observed["shutdown"] == {"closing": True}
    assert surface.bridge.closed is True


def test_the_staging_root_belongs_to_the_caller_not_the_window(tmp_path: Path) -> None:
    """`create_surface` builds; whoever staged the root removes it.

    `host.run` is that caller and uses a TemporaryDirectory (asserted against the fake
    toolkit in the unit tier). A window that deleted its own assets while open, or a
    surface that outlived them, is the failure this ownership split prevents.
    """
    webview = _require_environment()
    staged = stage_runtime_assets(tmp_path / "staged", transport=TransportConfig.native())
    surface = host.create_surface(DemoAppStateProvider(), staged, webview=webview)
    loaded = threading.Event()
    surface.window.events.loaded += loaded.set
    observed: dict[str, bool] = {}

    def drive() -> None:
        assert loaded.wait(20)
        observed["present_while_open"] = (staged / "index.html").is_file()
        surface.window.destroy()

    webview.start(drive, gui=select_backend())

    assert observed["present_while_open"] is True
    assert staged.is_dir(), "the caller owns the staging root, so it survives a close"
    assert surface.bridge.closed is True
