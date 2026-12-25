"""Escape dismisses the topmost layer, and nothing else (M6-DESKTOP-UI.1).

The window used to treat `Esc` as "leave": the menu bound the key to the exit row, and a
form field that consumed the key still let the same keypress bubble up to that binding, so
one `Esc` could close a panel and the application together. Both halves are pinned here on
the real staged page — the actual `app.js`, `screens.js` and `menu-actions.js`, served by
the actual dev server, in front of the real screen provider.

Five ladders, one per required behaviour:

- **A** a panel (the menu's submenu) closes, the menu behind it survives;
- **B** two nested layers need two presses, and a third at the menu does nothing;
- **C** at the menu there is nothing to dismiss, so the window simply stays;
- **D** the explicit exit (`S`) still closes it, through the same shutdown handshake;
- **E** the keyboard goes back to the menu item that opened the panel.

Chrome is required; without it the module skips with the reason rather than passing
vacuously.
"""

from __future__ import annotations

import contextlib
import html as html_module
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fixtures.desktop_browser import CHROME, launch, probe, run_chrome, url
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_RFC,
    DesktopScreenProvider,
    ScriptedSatGateway,
    build_screen_provider,
)
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.domain.enums.request_state import RequestState
from support.installation import build_installation, seed_launch

pytestmark = pytest.mark.skipif(CHROME is None, reason="no headless Chrome available")

#: The wait the probes share: real answers, real polling, no tight loop (a tight timer
#: burns Chrome's virtual-time budget before a fetch can answer).
_UNTIL = """
  function until(test, done, ticks) {
    ticks = ticks || 0;
    if (test() || ticks > 18) { done(); return; }
    setTimeout(function () { until(test, done, ticks + 1); }, 200);
  }
  function panelScreen() {
    return document.getElementById("screen").getAttribute("data-screen");
  }
  //: The fixture installation holds November evidence and the pinned clock is in
  //: November, so both screens offer exactly one month - not a constant list (§7).
  function periodsReady() {
    return document.querySelectorAll("[data-period]").length === 1;
  }
  function runsReady() {
    return document.querySelectorAll("[data-run]").length === 1;
  }
  function doneState() {
    return document.getElementById("screen").getAttribute("data-screen-state") === "done";
  }
  function recordDetail() {
    return panelScreen() === "history" &&
      document.querySelectorAll("[data-run]").length === 0;
  }
"""


def observations(dom: str) -> dict[str, str]:
    """The ``data-probe-*`` attributes the driver published, unescaped."""
    return {
        name: html_module.unescape(value)
        for name, value in re.findall(r'data-probe-([a-z]+)="([^"]*)"', dom)
    }


@contextlib.contextmanager
def surface(tmp_path: Path) -> Iterator[tuple[Any, DesktopScreenProvider]]:
    """The staged surface with the real screen provider behind it, served over loopback."""
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1",)))
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=build_installation(tmp_path / "datos"),
        gateway=gateway,
        selected_client=DEMO_RFC,
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    handle = launch(DemoAppStateProvider(), tmp_path, screens=provider, progress=provider.progress)
    try:
        yield handle, provider
    finally:
        handle.close()


def recorded(handle: Any, name: str, body: str) -> dict[str, str]:
    """Drive a probe page served by ``handle`` and return what it recorded."""
    staged = handle.staged_dir
    assert staged is not None and staged.is_dir()
    page = probe(staged, name, _UNTIL + body)
    return observations(run_chrome(url(handle, page), mode="dom"))


def still_open(handle: Any, *, seconds: float = 1.0) -> None:
    """A short wait, then the assertion that no shutdown was ever requested."""
    deadline = time.monotonic() + seconds
    while not handle.bridge.closed and time.monotonic() < deadline:
        time.sleep(0.02)
    assert handle.bridge.closed is False, "the window was asked to close"
    assert handle.shutdown_requested.is_set() is False, "a shutdown was requested"


# --- A: one layer per press ---------------------------------------------------


_SUBMENU = """
  api.click("D");
  until(function () { return panelScreen() === "download"; }, function () {
    api.mark("opened", panelScreen());
    api.key("Escape");
    until(function () { return panelScreen() === ""; }, function () {
      api.mark("closed", String(window.SatScreens.isOpen()));
      api.mark("selected", api.current());
      api.mark("focused", api.focused());
      api.mark("label", api.label());
    });
  });
"""


def test_escape_closes_a_submenu_and_leaves_the_menu_standing(tmp_path: Path) -> None:
    """Test A: the panel closes, its parent menu stays, and the application runs on."""
    with surface(tmp_path) as (handle, _provider):
        seen = recorded(handle, "submenu", _SUBMENU)
        still_open(handle)

    assert seen.get("opened") == "download", "the screen really opened first"
    assert seen.get("closed") == "false", "the panel is gone"
    assert seen.get("selected") == "D", "the menu never moved"
    assert seen.get("focused") == "design-surface", "the keyboard is back on the menu"
    assert seen.get("label"), "the status line is still alive"


# --- B: nested layers ---------------------------------------------------------


_NESTED = """
  api.click("P");
  until(periodsReady, function () {
    api.key("Enter");
    until(doneState, function () {
      api.click("H");
      until(runsReady, function () {
        api.key("Enter");
        until(recordDetail, function () {
          api.key("Escape");
          setTimeout(function () {
            api.mark("afterfirst", panelScreen());
            api.mark("rows", String(document.querySelectorAll("[data-run]").length));
            api.key("Escape");
            setTimeout(function () {
              api.mark("aftersecond", panelScreen() === "" ? "menu" : panelScreen());
              api.key("Escape");
              setTimeout(function () {
                api.mark("afterthird", panelScreen() === "" ? "menu" : panelScreen());
                api.mark("selected", api.current());
              }, 200);
            }, 400);
          }, 600);
        });
      });
    });
  });
"""


def test_two_nested_layers_take_two_presses_and_a_third_does_nothing(tmp_path: Path) -> None:
    """Test B: record, then list, then the menu — and then nothing at all."""
    with surface(tmp_path) as (handle, _provider):
        seen = recorded(handle, "nested", _NESTED)
        still_open(handle)

    assert seen.get("afterfirst") == "history", "the record closed, the list did not"
    assert seen.get("rows") == "1", "the list is back, with its row"
    assert seen.get("aftersecond") == "menu", "the second press closed the panel"
    assert seen.get("afterthird") == "menu", "the third press left the menu as it was"
    assert seen.get("selected"), "the menu still has a selection"


# --- C: nothing open ----------------------------------------------------------


_MENU_ONLY = """
  api.key("Escape");
  api.key("Escape");
  setTimeout(function () {
    api.mark("panel", panelScreen() === "" ? "menu" : panelScreen());
    api.mark("selected", api.current());
    api.mark("focused", api.focused());
  }, 300);
"""


def test_escape_at_the_menu_leaves_the_window_open(tmp_path: Path) -> None:
    """Test C: the menu has nothing above it, so `Esc` dismisses nothing and ends nothing."""
    with surface(tmp_path) as (handle, provider):
        seen = recorded(handle, "menuonly", _MENU_ONLY)
        still_open(handle)

    assert seen.get("panel") == "menu"
    assert seen.get("selected") == "C", "the exit row is not reached by `Esc`"
    assert seen.get("focused") == "design-surface"
    assert provider.runs.get(f"process-{DEMO_RFC}-2026-11") is None, (
        "no flow ran: nothing was activated"
    )


# --- D: the explicit exit -----------------------------------------------------


def test_s_still_closes_the_window(tmp_path: Path) -> None:
    """Test D: `S` is the one way out, and it still goes through the shutdown handshake."""
    with surface(tmp_path) as (handle, _provider):
        recorded(handle, "exit", 'api.key("S");')

        deadline = time.monotonic() + 10
        while not handle.shutdown_requested.is_set() and time.monotonic() < deadline:
            time.sleep(0.05)

        assert handle.shutdown_requested.is_set(), "the window was never asked to close"
        handle.thread.join(5)
        assert handle.bridge.closed is True


# --- E: focus -----------------------------------------------------------------


_FOCUS = """
  api.key("ArrowDown");
  api.key("ArrowDown");
  api.key("ArrowDown");
  api.key("ArrowDown");
  api.key("Enter");
  until(function () { return panelScreen() === "history"; }, function () {
    api.mark("openedfrom", api.current());
    api.key("Escape");
    setTimeout(function () {
      api.mark("focused", api.focused());
      api.mark("selected", api.current());
      api.mark("panel", panelScreen() === "" ? "menu" : panelScreen());
    }, 400);
  });
"""


def test_escape_returns_the_keyboard_to_the_menu_item_that_opened_the_panel(
    tmp_path: Path,
) -> None:
    """Test E: a panel opened from the keyboard closes back onto its own row."""
    with surface(tmp_path) as (handle, _provider):
        seen = recorded(handle, "focus", _FOCUS)
        still_open(handle)

    assert seen.get("openedfrom") == "H", "the keyboard opened history"
    assert seen.get("panel") == "menu"
    assert seen.get("selected") == "H", "the parent menu item is still the selection"
    assert seen.get("focused") == "design-surface", "and it holds the keyboard again"


# --- the panel is a layer, not a window --------------------------------------


def test_the_open_screen_is_marked_as_the_modal_layer(tmp_path: Path) -> None:
    """The panel already announces itself as a dialog; closing it must undo exactly that."""
    body = """
  api.click("V");
  until(function () { return panelScreen() === "verify"; }, function () {
    api.mark("role", document.getElementById("screen").getAttribute("role"));
    api.mark("hiddenopen", document.getElementById("screen").getAttribute("aria-hidden"));
    api.key("Escape");
    setTimeout(function () {
      api.mark("hiddenclosed", document.getElementById("screen").getAttribute("aria-hidden"));
    }, 400);
  });
"""
    with surface(tmp_path) as (handle, _provider):
        seen = recorded(handle, "modal", body)
        still_open(handle)

    assert seen.get("role") == "dialog"
    assert seen.get("hiddenopen") == "false"
    assert seen.get("hiddenclosed") == "true"
