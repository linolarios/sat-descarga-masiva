"""Browser evidence for the desktop surface: decode, compare, capture, drive.

Moved out of ``test_desktop_browser_flow.py`` verbatim (M6-DESKTOP-P1.1) because two
test modules now need the same ruler, and two copies of a PNG decoder is one copy too
many. The PNG reader is stdlib-only for the same reason the surface is: no test may
need a wheel the application does not ship.

Three things live here and nowhere else:

- ``compare`` — the pixel gate. ``MAE_LIMIT`` 0.5 and ``HARD_DELTA`` 60 are the P0
  thresholds, unchanged; a new state gets its own reference, never a looser ruler.
- ``capture`` — a screenshot that is **gated on the boot having settled**. The page
  paints a ``VERIFICANDO SISTEMA`` skeleton until the first answer arrives, so a capture
  that merely waited out ``--virtual-time-budget`` could photograph the skeleton and
  read as a pixel regression. ``capture`` dumps the DOM first and refuses to shoot
  unless the marker it was given is there.
- ``driver`` — a probe page: the staged ``index.html`` plus a script that waits for the
  boot to settle, acts like a person, and records what it saw in ``data-probe-*``
  attributes on ``<html>``. Attributes render nothing, so the same page can be measured
  and photographed.

``probe`` writes its page into the staging root it is handed, so callers must pass a
root they own. Every test stages under its own ``tmp_path``; the runtime-asset tests
that assert the staged tree *exactly* stage their own, and are never handed a probed
root.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sat_descarga_masiva.application.ports.desktop import (
    AppCommand,
    AppState,
    CommandResult,
)
from sat_descarga_masiva.desktop.devserver import serve
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets

SURFACE_WIDTH = 1536
SURFACE_HEIGHT = 1024
MAE_LIMIT = 0.5
HARD_DELTA = 60

ROOT = Path(__file__).resolve().parents[2]
CANDIDATE = ROOT / "desktop" / "design" / "evidence" / "candidate.png"
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chrome")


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


def run_chrome(url: str, *, mode: str, destination: Path | None = None) -> str:
    """Render one page and return its DOM, or photograph it.

    Every invocation gets its own throwaway profile directory. Without one, Chrome
    silently joins a *running* browser and `--screenshot` can then photograph a tab that
    is not this URL — which is exactly how a test suite takes a wrong frame and reports a
    pixel regression that nobody introduced. It also keeps the developer's own profile
    untouched.
    """
    arguments = [
        str(CHROME),
        "--headless=new",
        "--hide-scrollbars",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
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
    with tempfile.TemporaryDirectory(prefix="sat-chrome-") as profile:
        arguments.append(f"--user-data-dir={profile}")
        arguments.append(url)
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout


def capture(url: str, destination: Path, *, expect: str) -> str:
    """Photograph ``url`` only once the page says it has settled.

    ``--virtual-time-budget`` pauses while a fetch is pending, so in practice the frame
    is the rendered state; ``expect`` is what turns "in practice" into a gate. A launch
    that broke would fail here with the marker it never reached, instead of producing a
    skeleton PNG and a diff nobody can read.
    """
    dom = run_chrome(url, mode="dom")
    assert expect in dom, f"the page never reached {expect}; dom tail:\n{dom[-1500:]}"
    run_chrome(url, mode="screenshot", destination=destination)
    return dom


# --- the application as a surface sees it -----------------------------------


@dataclass
class FixedProvider:
    """A deterministic application: one state, one answer per command.

    ``refusal`` models the honest race the demo already covers — a state that offered a
    command and then declined it — without inventing a new adapter behaviour.
    """

    state: AppState
    refusal: CommandResult | None = None
    calls: list[AppCommand] = field(default_factory=list)

    def app_state(self) -> AppState:
        return self.state

    def execute(self, command: AppCommand) -> CommandResult:
        self.calls.append(command)
        if command not in self.state.available_commands:
            return CommandResult(accepted=False, detail="command not available")
        return self.refusal or CommandResult(accepted=True)


def launch(
    provider: Any,
    root: Path,
    *,
    token: str = "tok",
    staged_token: str | None = None,
    screens: Any = None,
    progress: Any = None,
) -> Any:
    """Stage the runtime under ``root`` and serve it; the caller closes the handle.

    ``staged_token`` is the token the *page* will send. Giving it a different value is
    how a lost backend is staged for real: the page loads (static files are not
    token-gated) and every ``POST /api/*`` comes back 403.

    ``screens`` and ``progress`` are the two optional halves of the surface the menu opens
    (M6-DESKTOP-UI): a launch that omits them answers ``UNKNOWN_METHOD`` to a screen read,
    which is how the P1.1 references keep their frames.
    """
    staged = stage_runtime_assets(
        root / "staged",
        transport=TransportConfig.http(base="/api", token=staged_token or token),
    )
    return serve(provider, staged_dir=staged, token=token, screens=screens, progress=progress)


def url(handle: Any, page: str = "index.html") -> str:
    return f"http://127.0.0.1:{handle.port}/{page}"


# --- a probe page: the staged surface, driven like a person ------------------

_DRIVER_PRELUDE = """
(function () {
  "use strict";
  var root = document.documentElement;
  var ticks = 0;
  function settled() {
    var state = root.getAttribute("data-sat-bridge");
    return state === "ready" || state === "unavailable" || state === "static";
  }
  var api = {
    key: function (name) {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true }));
    },
    click: function (key) {
      document.querySelector('#menu .row[data-key="' + key + '"]').click();
    },
    hover: function (key) {
      document
        .querySelector('#menu .row[data-key="' + key + '"]')
        .dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    },
    label: function () {
      var node = document.querySelector(".status-label");
      return node ? node.textContent : null;
    },
    text: function (selector) {
      var node = document.querySelector(selector);
      return node ? node.textContent : null;
    },
    current: function () {
      var row = document.querySelector("#menu .row.selected");
      return row ? row.getAttribute("data-key") : null;
    },
    focused: function () {
      return document.activeElement ? document.activeElement.id : null;
    },
    dimmed: function () {
      return document.querySelectorAll("#menu .row.is-unavailable").length;
    },
    mark: function (name, value) {
      root.setAttribute("data-probe-" + name, String(value));
    }
  };
  function go() {
"""

_DRIVER_SUFFIX = """
  }
  function wait() {
    if (settled() || ticks > 500) { go(); return; }
    ticks += 1;
    setTimeout(wait, 10);
  }
  wait();
})();
"""


def driver(body: str) -> str:
    """A probe driver: wait for the boot to settle, run ``body``, publish observations.

    ``api.mark`` writes a ``data-probe-*`` attribute, which renders nothing — so the
    same page can be measured for behaviour and photographed for pixels.
    """
    return _DRIVER_PRELUDE + body + _DRIVER_SUFFIX


def probe(staged: Path, name: str, body: str, *, revert_ms: int | None = None) -> str:
    """Write ``probe-<name>.html`` into ``staged`` and return its filename.

    ``revert_ms`` injects the feedback delay **before** ``menu-actions.js`` loads: the
    only test seam in the product, a plain global, never set by a launch. The caller
    owns ``staged``; a probed root is never the one a runtime-asset assertion inspects.
    """
    html = (staged / "index.html").read_text(encoding="utf-8")
    if revert_ms is not None:
        html = html.replace(
            '<script src="menu-actions.js"></script>',
            "  <script>window.__SAT_FEEDBACK__ = { revertMs: "
            + str(revert_ms)
            + ' };</script>\n  <script src="menu-actions.js"></script>',
            1,
        )
        assert "__SAT_FEEDBACK__" in html, "the feedback seam found no insertion point"
    html = html.replace("</body>", "  <script>" + driver(body) + "</script>\n</body>", 1)
    target = staged / f"probe-{name}.html"
    target.write_text(html, encoding="utf-8")
    return target.name
