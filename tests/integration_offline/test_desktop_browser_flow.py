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
import shutil
import struct
import subprocess
import zlib
from pathlib import Path
from typing import Any

import pytest

from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.desktop.devserver import DevServerState, serve
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets

_ROOT = Path(__file__).resolve().parents[2]
_CANDIDATE = _ROOT / "desktop" / "design" / "evidence" / "candidate.png"
_CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chrome")

SURFACE_WIDTH = 1536
SURFACE_HEIGHT = 1024
MAE_LIMIT = 0.5
HARD_DELTA = 60

pytestmark = pytest.mark.skipif(_CHROME is None, reason="no headless Chrome available")


# --- a stdlib PNG reader (RGB/RGBA, 8-bit, non-interlaced) -------------------


def _paeth(left: int, up: int, upleft: int) -> int:
    predicted = left + up - upleft
    distance_left = abs(predicted - left)
    distance_up = abs(predicted - up)
    distance_upleft = abs(predicted - upleft)
    if distance_left <= distance_up and distance_left <= distance_upleft:
        return left
    if distance_up <= distance_upleft:
        return up
    return upleft


def decode_png(path: Path) -> tuple[int, int, int, bytes]:  # noqa: PLR0912 (one branch per PNG filter)
    """Decode a PNG into ``(width, height, channels, rgb-bytes)``.

    The subset Chrome and the design tools emit: 8 bits per channel, RGB or RGBA,
    not interlaced. Anything else is a hard error rather than a silent guess.
    """
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    position = 8
    idat = bytearray()
    width = height = channels = 0
    while position < len(data):
        (length,) = struct.unpack(">I", data[position : position + 4])
        kind = data[position + 4 : position + 8]
        body = data[position + 8 : position + 8 + length]
        position += 12 + length
        if kind == b"IHDR":
            width, height = struct.unpack(">II", body[:8])
            depth, colour, _, _, interlace = body[8], body[9], body[10], body[11], body[12]
            assert depth == 8, f"{path}: only 8-bit channels are supported"
            assert colour in (2, 6), f"{path}: only RGB/RGBA are supported"
            assert interlace == 0, f"{path}: interlaced PNGs are not supported"
            channels = 3 if colour == 2 else 4
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break

    stride = width * channels
    raw = zlib.decompress(bytes(idat))
    out = bytearray(height * stride)
    previous = bytearray(stride)
    position = 0
    for row in range(height):
        filter_type = raw[position]
        position += 1
        line = bytearray(raw[position : position + stride])
        position += stride
        if filter_type == 1:  # Sub
            for index in range(channels, stride):
                line[index] = (line[index] + line[index - channels]) & 0xFF
        elif filter_type == 2:  # Up
            line = bytearray(
                (value + above) & 0xFF for value, above in zip(line, previous, strict=True)
            )
        elif filter_type == 3:  # Average
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                line[index] = (line[index] + ((left + previous[index]) >> 1)) & 0xFF
        elif filter_type == 4:  # Paeth
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                upleft = previous[index - channels] if index >= channels else 0
                line[index] = (line[index] + _paeth(left, previous[index], upleft)) & 0xFF
        elif filter_type != 0:
            raise AssertionError(f"{path}: unknown PNG filter {filter_type}")
        out[row * stride : (row + 1) * stride] = line
        previous = line
    return width, height, channels, bytes(out)


def _rgb(width: int, height: int, channels: int, pixels: bytes) -> bytes:
    """Drop an alpha channel if there is one: the reference has none."""
    if channels == 3:
        return pixels
    stride = width * channels
    out = bytearray(width * height * 3)
    for row in range(height):
        for column in range(width):
            source = row * stride + column * channels
            target = (row * width + column) * 3
            out[target : target + 3] = pixels[source : source + 3]
    return bytes(out)


def compare(reference: Path, rendered: Path) -> tuple[float, int, tuple[int, int]]:
    """``(MAE, pixels over the hard delta, size)`` for two PNGs of the same surface."""
    ref_width, ref_height, ref_channels, ref_pixels = decode_png(reference)
    out_width, out_height, out_channels, out_pixels = decode_png(rendered)
    assert (ref_width, ref_height) == (out_width, out_height), "the surface size changed"
    assert (ref_width, ref_height) == (SURFACE_WIDTH, SURFACE_HEIGHT)

    left = _rgb(ref_width, ref_height, ref_channels, ref_pixels)
    right = _rgb(out_width, out_height, out_channels, out_pixels)

    total = 0
    hard = 0
    for index in range(0, len(left), 3):
        deltas = (
            abs(left[index] - right[index]),
            abs(left[index + 1] - right[index + 1]),
            abs(left[index + 2] - right[index + 2]),
        )
        total += deltas[0] + deltas[1] + deltas[2]
        if max(deltas) > HARD_DELTA:
            hard += 1
    return total / (ref_width * ref_height * 3), hard, (ref_width, ref_height)


# --- chrome -----------------------------------------------------------------


def _chrome(url: str, *, mode: str, destination: Path | None = None) -> str:
    arguments = [
        str(_CHROME),
        "--headless=new",
        "--hide-scrollbars",
        "--disable-gpu",
        "--no-first-run",
        "--force-device-scale-factor=1",
        f"--window-size={SURFACE_WIDTH},{SURFACE_HEIGHT}",
        "--virtual-time-budget=4000",
        "--run-all-compositor-stages-before-draw",
    ]
    if mode == "dom":
        arguments.append("--dump-dom")
    else:
        assert destination is not None
        arguments.append(f"--screenshot={destination}")
    arguments.append(url)
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout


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
    rendered = tmp_path / "rendered.png"
    _chrome(_url(server), mode="screenshot", destination=rendered)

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
        for key in ("D", "P", "H", "V", "C"):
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
    ]
    assert f'data-sat-commands="{",".join(state["commands"])}"' in dom
