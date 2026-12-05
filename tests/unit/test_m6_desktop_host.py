"""M6-DESKTOP-P1: the native host, asserted against a fake toolkit.

`webview` is imported inside ``run`` — not at module scope — so this module is
importable and testable on the machine ``make check`` runs on, which has no GUI stack.
The fake toolkit below therefore tests the *contract with pywebview*, which is what
can be wrong:

- one window, over the **staged** entry document (never the design directory);
- ``js_api`` is the four-method adapter, so the page can only reach the allowlist;
- ``gui=`` is the platform's backend, decided by ``select_backend()``;
- both ways of closing converge on ``confirm_closed``: the page's ``shutdown`` path
  destroys the window, and a window-manager close skips the request entirely;
- the staging root is gone once ``start()`` returns, and nothing from ``design/``,
  ``tools/`` or ``test/`` was ever inside it.

Construction order is asserted, not assumed — acceptance criterion 17 for the native
transport:

> No construction cycle exists in either transport. Devserver: the bridge callback
> closes over devserver-owned events, never the handle (L2). Native host: the bridge
> callback references the host instance and resolves the window late, never capturing
> a constructor-time window (H1–H3). Both transports enforce construction order
> through automated tests.

H4 and H5 complete the lifecycle coverage: destruction is idempotent and the toolkit's
``closed`` event confirms closure exactly once, so repeated requests and repeated event
delivery cannot produce a second teardown or a second confirmation.

The real toolkit is exercised by the ``desktop_native`` tier, which is excluded from
``make check`` because it needs a display server.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sat_descarga_masiva.desktop import host
from sat_descarga_masiva.desktop.api import WebViewApi
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.desktop.platform_backend import select_backend
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets


class _FakeEvent:
    """pywebview's ``Event``: ``+=`` registers, and the loop fires when it pleases."""

    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def __iadd__(self, handler: Any) -> _FakeEvent:
        self.handlers.append(handler)
        return self

    def fire(self) -> None:
        for handler in list(self.handlers):
            handler()


class _FakeWindow:
    def __init__(self, title: str, url: str, js_api: Any, width: int, height: int) -> None:
        self.title = title
        self.url = url
        self.js_api = js_api
        self.width = width
        self.height = height
        self.events = SimpleNamespace(closed=_FakeEvent())
        self.destroyed = 0
        self.listing: set[str] = set()

    def destroy(self) -> None:
        self.destroyed += 1
        self.events.closed.fire()


class _FakeWebview:
    """A toolkit that records the construction and lets a test script the loop."""

    def __init__(self, on_start: Any = None, timeline: list[str] | None = None) -> None:
        self.created: list[_FakeWindow] = []
        self.started = 0
        self.gui: str | None = None
        self.settings: dict[str, Any] = {}
        self.timeline = timeline
        self._on_start = on_start

    def create_window(
        self,
        title: str,
        *,
        url: str,
        js_api: Any,
        width: int,
        height: int,
    ) -> _FakeWindow:
        if self.timeline is not None:
            self.timeline.append("create_window")
        window = _FakeWindow(title, url, js_api, width, height)
        staged = Path(url).parent
        window.listing = {
            path.relative_to(staged).as_posix() for path in staged.rglob("*") if path.is_file()
        }
        self.created.append(window)
        return window

    def start(self, func: Any = None, gui: str | None = None) -> None:
        self.started += 1
        self.gui = gui
        if self._on_start is not None:
            self._on_start(self.created[0], self)


def _run(on_start: Any = None) -> _FakeWebview:
    toolkit = _FakeWebview(on_start)
    assert host.run(DemoAppStateProvider(), webview=toolkit) == 0
    return toolkit


def test_the_window_loads_the_staged_entry_document() -> None:
    toolkit = _run()

    window = toolkit.created[0]
    staged = Path(window.url).parent
    assert Path(window.url).name == "index.html"
    assert "sat-desktop-" in staged.name
    assert window.title == host.WINDOW_TITLE
    assert (window.width, window.height) == (host.SURFACE_WIDTH, host.SURFACE_HEIGHT)


def test_the_page_can_only_reach_the_seven_method_api() -> None:
    toolkit = _run()

    api = toolkit.created[0].js_api
    assert isinstance(api, WebViewApi)
    assert {name for name in dir(api) if not name.startswith("_")} == {
        "ping",
        "get_app_state",
        "activate_menu",
        "screen_query",
        "screen_action",
        "get_progress",
        "shutdown",
    }


def test_the_backend_is_the_one_this_platform_gets() -> None:
    toolkit = _run()

    assert toolkit.gui == select_backend()
    assert toolkit.started == 1


def test_the_smoke_test_debugging_port_reaches_the_toolkit_before_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pywebview builds its own AdditionalBrowserArguments, so the WebView2 environment
    # variable is never read; REMOTE_DEBUGGING_PORT is the switch that opens the endpoint.
    # It must be set before the loop starts, because that is when pywebview creates the
    # native window and reads its settings.
    monkeypatch.setenv(host.REMOTE_DEBUGGING_ENV, "64879")
    seen: list[Any] = []

    def on_start(window: _FakeWindow, toolkit: _FakeWebview) -> None:
        seen.append(toolkit.settings.get("REMOTE_DEBUGGING_PORT"))
        window.destroy()

    _run(on_start)

    assert seen == [64879]


def test_a_normal_launch_opens_no_remote_debugging_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(host.REMOTE_DEBUGGING_ENV, raising=False)

    toolkit = _run()

    assert "REMOTE_DEBUGGING_PORT" not in toolkit.settings


def test_nothing_from_the_design_directory_is_staged() -> None:
    toolkit = _run()

    listing = toolkit.created[0].listing
    assert listing == {
        "index.html",
        "styles.css",
        "app.js",
        "bridge.js",
        "clock.js",
        "render.js",
        "screens.js",
        "menu-actions.js",
        "transport-config.js",
        "assets/fonts/PerfectDOSVGA437Win.ttf",
    }
    assert not {"design", "tools", "test"} & {name.split("/")[0] for name in listing}


def test_the_staged_transport_is_the_native_one() -> None:
    seen: list[str] = []

    def on_start(window: _FakeWindow, toolkit: _FakeWebview) -> None:
        config = Path(window.url).parent / "transport-config.js"
        seen.append(config.read_text(encoding="utf-8"))
        window.destroy()

    _run(on_start)

    assert '"mode": "pywebview"' in seen[0]


def test_the_staging_root_survives_until_the_loop_returns() -> None:
    # The files must exist while the window is open; that is why the root outlives
    # construction, and why cleanup is asserted after `start()` returns.
    observed: list[bool] = []

    def on_start(window: _FakeWindow, toolkit: _FakeWebview) -> None:
        observed.append(Path(window.url).is_file())
        window.destroy()

    _run(on_start)

    assert observed == [True]


def test_the_staging_root_is_removed_when_the_loop_returns() -> None:
    staged: list[Path] = []

    def on_start(window: _FakeWindow, toolkit: _FakeWebview) -> None:
        staged.append(Path(window.url).parent)
        window.destroy()

    _run(on_start)

    assert staged and not staged[0].exists()


def test_a_window_manager_close_confirms_the_bridge() -> None:
    bridges: list[Any] = []

    def on_start(window: _FakeWindow, toolkit: _FakeWebview) -> None:
        bridges.append(window.js_api._bridge)  # noqa: SLF001 - the seam under test
        window.events.closed.fire()  # the user closed the window: no request involved

    _run(on_start)

    assert bridges[0].closed is True


def test_the_page_shutdown_path_destroys_the_window_then_confirms() -> None:
    observed: dict[str, Any] = {}

    def on_start(window: _FakeWindow, toolkit: _FakeWebview) -> None:
        api = window.js_api
        observed["exit"] = api.activate_menu("r-1", {"key": "S"})["result"]
        observed["destroyed_before"] = window.destroyed
        api.shutdown("r-2", {})
        observed["destroyed_after"] = window.destroyed
        observed["bridge"] = window.js_api._bridge.state.value  # noqa: SLF001

    _run(on_start)

    assert observed["exit"] == {"action": "exit"}
    assert observed["destroyed_before"] == 0
    assert observed["destroyed_after"] == 1
    assert observed["bridge"] == "closed"


def test_an_activation_never_closes_the_window() -> None:
    observed: dict[str, Any] = {}

    def on_start(window: _FakeWindow, toolkit: _FakeWebview) -> None:
        window.js_api.activate_menu("r-1", {"key": "D"})
        observed["destroyed"] = window.destroyed
        observed["state"] = window.js_api._bridge.state.value  # noqa: SLF001
        window.destroy()

    _run(on_start)

    assert observed == {"destroyed": 0, "state": "open"}


def test_the_toolkit_is_imported_where_it_is_used() -> None:
    # A module-level `import webview` would make this module unimportable on CI.
    tree = ast.parse(Path(host.__file__ or "").read_text(encoding="utf-8"))
    module_level = [
        alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names
    ]

    assert "webview" not in module_level


# --- H1-H5: late-bound construction, the same discipline as the dev server ---
#
# The dev server owns its stop events *before* the bridge exists (L2). The native
# host owes the same guarantee in the other direction: the bridge exists before the
# window, and its close callback resolves the window when it is asked to, never at
# construction time. These five tests are that guarantee, not a code-shape review:
# each one drives the host and observes what actually happened.


def _staged(tmp_path: Path) -> Path:
    return stage_runtime_assets(tmp_path / "staged", transport=TransportConfig.native())


def _host(tmp_path: Path, toolkit: Any | None = None) -> Any:
    # Always the fake: the unit tier must not need pywebview, let alone GTK.
    return host.NativeHost(
        DemoAppStateProvider(), _staged(tmp_path), webview=toolkit or _FakeWebview()
    )


def test_host_builds_bridge_before_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """H1 — the bridge exists before the window it will close.

    The bridge must be constructible with no window at all: a callback that needed one
    could only be written after `create_window`, which is exactly the cycle the
    dev server removed.
    """
    timeline: list[str] = []
    original = host.DesktopBridge.__init__

    def recording_init(self: Any, *args: Any, **kwargs: Any) -> None:
        timeline.append("bridge")
        original(self, *args, **kwargs)

    monkeypatch.setattr(host.DesktopBridge, "__init__", recording_init)
    toolkit = _FakeWebview(timeline=timeline)

    assert host.run(DemoAppStateProvider(), webview=toolkit) == 0

    assert timeline == ["bridge", "create_window"]
    assert toolkit.created, "the window was created after the bridge, not instead of it"


def test_close_callback_holds_no_window_reference_at_construction(tmp_path: Path) -> None:
    """H2 — the callback is the host's method, and it resolves the window late.

    The dynamic half matters: a callback that captured *some* window at construction
    would still pass an inspection of its own source. So the host is built with no
    window, and a window it has never seen is then installed and must be the one that
    gets destroyed.
    """
    host_ = _host(tmp_path)
    callback = host_._bridge._on_close_requested  # noqa: SLF001 - the seam under test

    assert callback.__self__ is host_
    assert callback.__func__ is host.NativeHost._on_close_requested
    assert callback.__closure__ is None, "a captured window or toolkit would be a closure cell"
    assert host_._window is None  # noqa: SLF001 - nothing was captured at construction

    stranger = _FakeWindow("late", "file:///tmp/index.html", js_api=None, width=1, height=1)
    host_._window = stranger  # noqa: SLF001 - installed after construction, on purpose

    callback()

    assert stranger.destroyed == 1, "the callback must resolve the window when it runs"


def test_close_before_window_raises_not_noops(tmp_path: Path) -> None:
    """H3 — a close with no window is a programming error, said out loud.

    Ignoring it would leave a surface that believes it is closing and never does; an
    `AttributeError` on `None.destroy()` would say nothing about why.
    """
    host_ = _host(tmp_path)

    with pytest.raises(RuntimeError) as caught:
        host_._on_close_requested()  # noqa: SLF001 - the lifecycle verb under test

    message = str(caught.value).lower()
    assert "before" in message and "window" in message
    assert not isinstance(caught.value, AttributeError)
    assert host_.bridge.state.value == "open", "a refused close must not move the lifecycle"


def test_close_after_window_destroys_exactly_once(tmp_path: Path) -> None:
    """H4 — repeated close requests are harmless, and only one destroy happens."""
    host_ = _host(tmp_path)
    surface = host_.open()

    host_._on_close_requested()  # noqa: SLF001
    host_._on_close_requested()  # noqa: SLF001

    assert surface.window.destroyed == 1


def test_the_host_unit_tier_never_imports_the_toolkit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No GTK, no pywebview: the fake is the only toolkit the unit tier touches.

    ``sys.modules["webview"] = None`` makes any real ``import webview`` raise, so this
    fails loudly if a code path starts reaching for the toolkit on its own.
    """
    monkeypatch.setitem(sys.modules, "webview", None)

    host_ = _host(tmp_path)
    surface = host_.open()
    host_._on_close_requested()  # noqa: SLF001

    assert surface.window.destroyed == 1
    assert surface.bridge.state.value == "closed"


def test_closed_event_confirms_closed_once(tmp_path: Path) -> None:
    """H5 — the toolkit's `closed` event is the only thing that confirms closure.

    Delivered twice (a toolkit racing its own teardown), it must still confirm once:
    the bridge's state transition stays idempotent and the surface does not report a
    second closure it never had.
    """
    host_ = _host(tmp_path)
    surface = host_.open()
    confirmations: list[int] = []
    original = surface.bridge.confirm_closed

    def counting() -> None:
        confirmations.append(1)
        original()

    surface.bridge.confirm_closed = counting  # type: ignore[method-assign]

    surface.window.events.closed.fire()
    surface.window.events.closed.fire()

    assert len(confirmations) == 1
    assert surface.bridge.state.value == "closed"
