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
from typing import Any, cast

import pytest

from sat_descarga_masiva.composition.providers.desktop import build_screen_provider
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


def test_the_page_can_ask_for_the_close_and_the_loop_returns(tmp_path: Path) -> None:
    """The quit as the product does it: the *page* quits, not Python.

    The test above calls ``surface.api.shutdown`` from a Python driver thread, which proves the
    host's half. The application's real path is one step longer: the page presses Salir, the
    bridge answers ``exit``, and the page calls ``window.pywebview.api.shutdown()``. That call
    arrives on a thread pywebview starts for it (``util.js_bridge_call``) and the host destroys
    the window *inside* it, so the destroy runs on a thread pywebview is still using to answer
    the page — the exact shape the Windows runner hung in, and the reason this test exists.

    If this test ever hangs, that is the finding, not a flake: the tier is opt-in for it.
    """
    webview = _require_environment()
    staged = stage_runtime_assets(tmp_path / "staged", transport=TransportConfig.native())
    surface = host.create_surface(DemoAppStateProvider(), staged, webview=webview)
    loaded = threading.Event()
    surface.window.events.loaded += loaded.set
    observed: dict[str, object] = {}
    asked = threading.Event()

    def drive() -> None:
        assert loaded.wait(20), "the page never finished loading"
        # The page's own quit, all the way: Salir → `menu:activate` → bridge `exit` → page
        # `shutdown` → host `window.destroy()` → toolkit `closed` → the loop returns.
        surface.window.evaluate_js(
            "document.dispatchEvent(new KeyboardEvent('keydown',{key:'S',bubbles:true}))"
        )
        observed["bridge"] = surface.window.evaluate_js(
            "document.documentElement.dataset.satBridge"
        )
        asked.set()

    webview.start(drive, gui=select_backend())

    assert asked.is_set(), "the page never asked for the close"
    assert observed["bridge"] in (None, "ready"), "the page never reached the bridge at all"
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


def test_the_five_screens_answer_in_a_real_window_and_its_directory_goes_with_it(
    tmp_path: Path,
) -> None:
    """The screens' data path over the real transport, and the launch's cleanup after it.

    The browser tier proves the panel and the pixels; this proves the two things it cannot:
    that pywebview's *injected* API answers ``screen_query`` for all five screens through
    the same bridge a click uses, and that the directory a real launch created is gone once
    the window is. Navigation is asserted where it is decided — ``activate_menu`` hands the
    screen keys over as ``deferred`` — because driving the page's own panel is the browser
    tier's job, and a second implementation of it here would drift.
    """
    webview = _require_environment()
    screens = build_screen_provider()
    workspace = screens.workspace
    assert workspace is not None
    staged = stage_runtime_assets(tmp_path / "staged", transport=TransportConfig.native())
    surface = host.create_surface(
        DemoAppStateProvider(),
        staged,
        screens=screens,
        progress=screens.progress,
        webview=webview,
    )
    loaded = threading.Event()
    surface.window.events.loaded += loaded.set
    observed: dict[str, object] = {}

    def drive() -> None:
        assert loaded.wait(20), "the page never finished loading"
        observed["screens"] = {
            name: surface.api.screen_query(f"q-{name}", {"screen": name})
            for name in ("download", "process", "history", "verify", "configure")
        }
        observed["handed_over"] = surface.api.activate_menu("q-menu", {"key": "V"})["result"]
        observed["workspace_while_open"] = workspace.path.is_dir()
        surface.window.destroy()

    webview.start(drive, gui=select_backend())

    answers = cast("dict[str, dict[str, Any]]", observed["screens"])
    assert sorted(answers) == ["configure", "download", "history", "process", "verify"]
    for name, answer in answers.items():
        assert answer["ok"] is True, f"{name} refused over the native bridge"
        assert answer["result"]["screen"] == name
    assert observed["handed_over"] == {"action": "deferred", "message": None}
    assert observed["workspace_while_open"] is True, "the launch writes while the window lives"

    assert screens.close() is True
    assert not workspace.path.exists(), "a closed window takes its launch directory with it"
