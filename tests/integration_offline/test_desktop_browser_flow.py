"""M6-DESKTOP-P1: the real page, over the real transport, in a real browser.

This is the only test that crosses every seam at once: the staged allowlist is served
by the actual dev server, the actual `bridge.js` talks to it over HTTP, the actual
`menu-actions.js` drives the actual `DesktopBridge` in front of the demo provider, and
Chrome renders the result at the canonical 1536x1024 surface.

Two things it proves that no unit test can:

- **the P0 appearance is unchanged.** The screenshot is compared against
  `desktop/design/evidence/candidate.png` with MAE <= 0.5 and *zero* pixels whose
  channel delta exceeds 60 — strict on purpose, because "a few pixels moved" is how a
  design regression starts. The images are decoded with the standard library only
  (``zlib`` plus the filter algorithms from the PNG spec); the design tools use PIL,
  but a test must not depend on a package the project does not ship.
- **the exit chain reaches the transport.** `S` answers ``{"action":"exit"}`` and only
  then is `shutdown` called; the response comes back complete, the bridge ends
  ``CLOSED``, the serving thread ends, and the staging root is gone.

Chrome is required; without it the module skips with the reason rather than passing
vacuously.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fixtures.desktop_browser import (
    CANDIDATE as _CANDIDATE,
)
from fixtures.desktop_browser import (
    CHROME as _CHROME,
)
from fixtures.desktop_browser import (
    HARD_DELTA,
    MAE_LIMIT,
    SURFACE_HEIGHT,
    SURFACE_WIDTH,
    capture,
    compare,
)
from fixtures.desktop_browser import (
    run_chrome as _chrome,
)
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.desktop.devserver import DevServerState, serve
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets

pytestmark = pytest.mark.skipif(_CHROME is None, reason="no headless Chrome available")


# --- fixtures ---------------------------------------------------------------


@pytest.fixture()
def server(tmp_path: Path) -> Any:
    staged = stage_runtime_assets(
        tmp_path / "staged", transport=TransportConfig.http(base="/api", token="tok-e2e")
    )
    handle = serve(DemoAppStateProvider(), staged_dir=staged, token="tok-e2e")
    try:
        yield handle
    finally:
        handle.close()


def _url(handle: Any) -> str:
    return f"http://127.0.0.1:{handle.port}/"


def _post(handle: Any, method: str, params: dict[str, Any], request_id: str) -> tuple[int, bytes]:
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", handle.port, timeout=10)
    body = json.dumps({"id": request_id, "params": params}).encode("utf-8")
    try:
        connection.request(
            "POST",
            f"/api/{method}",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "X-Sat-Token": handle.token,
            },
        )
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


# --- the page, in the browser ----------------------------------------------


def test_the_page_boots_over_the_http_transport(server: Any) -> None:
    dom = _chrome(_url(server), mode="dom")

    assert 'data-sat-bridge="ready"' in dom
    assert 'data-sat-mode="http"' in dom
    # The state really came back from the application, not from the markup.
    assert 'data-sat-commands="download_from_sat,process_period' in dom
    assert "ACME SA DE CV" in dom
    assert "SISTEMA LISTO" in dom


def test_the_p0_appearance_is_unchanged(server: Any, tmp_path: Path) -> None:
    import os

    rendered = tmp_path / "rendered.png"
    # The frame is only taken once the boot has settled: P1.1 paints a checking skeleton
    # ahead of the state, and `capture` refuses to shoot before `ready`.
    capture(_url(server), rendered, expect='data-sat-bridge="ready"')

    # A *deliberate* copy change is pinned explicitly (`SAT_UPDATE_REFERENCES=1`), exactly
    # as the per-state references in `test_desktop_browser_states.py` are; an ordinary run
    # has no way to accept a drift. The thresholds are never relaxed.
    if os.environ.get("SAT_UPDATE_REFERENCES") == "1":
        _CANDIDATE.write_bytes(rendered.read_bytes())

    mae, hard, size = compare(_CANDIDATE, rendered)

    assert size == (SURFACE_WIDTH, SURFACE_HEIGHT)
    assert mae <= MAE_LIMIT, f"mean absolute error {mae:.4f} exceeds {MAE_LIMIT}"
    assert hard == 0, f"{hard} pixels differ by more than {HARD_DELTA}"


def test_a_healthy_surface_shows_no_error(server: Any) -> None:
    dom = _chrome(_url(server), mode="dom")

    assert "ERROR:" not in dom
    assert 'data-sat-bridge="unavailable"' not in dom


# --- the exit chain, end to end --------------------------------------------


def test_the_exit_chain_closes_the_transport(tmp_path: Path) -> None:
    staged = stage_runtime_assets(
        tmp_path / "staged", transport=TransportConfig.http(base="/api", token="tok-exit")
    )
    handle = serve(DemoAppStateProvider(), staged_dir=staged, token="tok-exit")
    try:
        # 1. The activation of `S` is answered, and the application is not asked.
        status, body = _post(handle, "activate_menu", {"key": "S"}, "r-1")
        assert status == 200
        assert json.loads(body)["result"] == {"action": "exit"}
        assert handle.bridge.state.value == "open"

        # 2. The page then asks for the window to close.
        status, body = _post(handle, "shutdown", {}, "r-2")
        assert status == 200
        assert json.loads(body) == {"id": "r-2", "ok": True, "result": {"closing": True}}
        assert handle.bridge.state.value in {"closing", "closed"}

        # 3. The server stops, the bridge confirms, the staging root goes away.
        handle.thread.join(5)
        assert not handle.thread.is_alive()
        assert handle.bridge.closed is True
        assert handle.staged_dir is not None and handle.staged_dir.exists()

        handle.close()
        assert handle.state is DevServerState.CLOSED
        assert not staged.exists()
        handle.close()  # idempotent
    finally:
        handle.close()


def test_a_command_never_closes_the_transport(tmp_path: Path) -> None:
    staged = stage_runtime_assets(
        tmp_path / "staged", transport=TransportConfig.http(base="/api", token="tok-cmd")
    )
    handle = serve(DemoAppStateProvider(), staged_dir=staged, token="tok-cmd")
    try:
        for key in ("D", "P", "H", "V", "C", "A"):
            status, body = _post(handle, "activate_menu", {"key": key}, f"r-{key}")
            assert status == 200
            assert json.loads(body)["result"] == {"action": "deferred", "message": None}
        assert handle.thread.is_alive()
        assert handle.bridge.state.value == "open"
    finally:
        handle.close()


def test_the_browser_and_the_bridge_agree_on_the_state(server: Any) -> None:
    """The same read through Python and through the page must say the same thing."""
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    body = json.dumps({"id": "r-1", "params": {}}).encode("utf-8")
    try:
        connection.request(
            "POST",
            "/api/get_app_state",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "X-Sat-Token": server.token,
            },
        )
        state = json.loads(connection.getresponse().read())["result"]
    finally:
        connection.close()

    dom = _chrome(_url(server), mode="dom")

    assert state["commands"] == [
        "download_from_sat",
        "process_period",
        "history_and_status",
        "verify_system",
        "configure",
        "accounts",
    ]
    assert f'data-sat-commands="{",".join(state["commands"])}"' in dom
