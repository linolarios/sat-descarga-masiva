"""The exact files a desktop surface ships, and the only way to stage them.

The repo's ``desktop/`` is a *design* directory: beside the page it holds
``design/`` (the pinned reference PNG and its measurement evidence), ``tools/``
(the capture and measurement scripts) and ``test/`` (the browser spec pages). None
of that belongs inside a window, and "serve the directory and filter the paths"
would make that a promise a regex has to keep. So the runtime is an **allowlist
copied into a staging root**: a file that is not named here does not exist for the
surface, and ``/design/...`` is a 404 because there is nothing to serve, not because
a rule refused it.

``transport-config.js`` is the one generated entry: the same source ships with
``{mode:"none"}`` (used by the plain ``file://`` screenshot path) and is rewritten
per launch, so the transport is *chosen* by the launcher rather than sniffed at
runtime. A surface that guessed would eventually guess wrong and silently talk to
the wrong thing.

Staging is a hard error if any listed file is missing: a partially staged surface
opens a window with missing styles or a broken font, which looks like a rendering
bug and is not one.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = [
    "DEFAULT_SOURCE_DIR",
    "DESIGN_INSTANT",
    "MODE_CLOCK_FROZEN",
    "MODE_CLOCK_LIVE",
    "MODE_CLOCK_NONE",
    "MODE_HTTP",
    "MODE_NATIVE",
    "MODE_STATIC",
    "RUNTIME_ASSETS",
    "TRANSPORT_CONFIG_ASSET",
    "RuntimeAssetError",
    "TransportConfig",
    "stage_runtime_assets",
]

#: ``<repo>/desktop`` — the design directory the runtime is staged *from*.
DEFAULT_SOURCE_DIR: Final[Path] = Path(__file__).resolve().parents[3] / "desktop"

#: Everything a surface needs, and nothing else. Paths are relative to ``desktop/``.
RUNTIME_ASSETS: Final[tuple[str, ...]] = (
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
)

#: The single file rewritten at staging time.
TRANSPORT_CONFIG_ASSET: Final[str] = "transport-config.js"

MODE_NATIVE: Final[str] = "pywebview"
MODE_HTTP: Final[str] = "http"
MODE_STATIC: Final[str] = "none"

#: Clock modes. The header stamp is *chosen* by the launcher for the same reason the
#: transport is: a static snapshot has no backend and must not repaint the design, a
#: dev server and every browser gate want the pinned instant, and a real window is the
#: only place a real clock is honest.
MODE_CLOCK_NONE: Final[str] = "none"
MODE_CLOCK_FROZEN: Final[str] = "frozen"
MODE_CLOCK_LIVE: Final[str] = "live"

#: The instant the P0 design pins: ``SÁB 28 NOV 2026`` / ``10:24``. 2026-11-28 is a
#: Saturday, which is what makes the frozen render byte-identical to the reference.
DESIGN_INSTANT: Final[dict[str, int]] = {
    "year": 2026,
    "month": 11,
    "day": 28,
    "hour": 10,
    "minute": 24,
}


class RuntimeAssetError(RuntimeError):
    """A listed runtime asset is missing from the source tree."""

    def __init__(self, missing: tuple[str, ...], source: Path) -> None:
        super().__init__(f"the desktop source {source} is missing {list(missing)}")
        self.missing = missing
        self.source = source


@dataclass(frozen=True)
class TransportConfig:
    """How the staged page is to reach the application, in the page's own words.

    ``base`` and ``token`` exist only for the loopback transport: the native surface
    calls ``window.pywebview.api`` and needs neither, and a static snapshot has no
    backend at all.

    ``clock`` is the header stamp's mode, chosen here rather than guessed by the page
    (see ``MODE_CLOCK_*``). It defaults to ``frozen`` so that every test, gate and dev
    server gets the pinned design instant unless it asks for something else.
    """

    mode: str
    base: str | None = None
    token: str | None = None
    clock: str = MODE_CLOCK_FROZEN

    @classmethod
    def native(cls) -> TransportConfig:
        """A real window: the one mode where a real clock is honest."""
        return cls(mode=MODE_NATIVE, clock=MODE_CLOCK_LIVE)

    @classmethod
    def http(
        cls, *, base: str, token: str, clock: str = MODE_CLOCK_FROZEN
    ) -> TransportConfig:
        return cls(mode=MODE_HTTP, base=base, token=token, clock=clock)

    @classmethod
    def static(cls) -> TransportConfig:
        """The ``file://`` snapshot: no backend, and no timer of any kind."""
        return cls(mode=MODE_STATIC, clock=MODE_CLOCK_NONE)

    def script(self) -> str:
        """The JavaScript that declares this transport and clock, as a deterministic body."""
        payload: dict[str, str] = {"mode": self.mode}
        if self.base is not None:
            payload["base"] = self.base
        if self.token is not None:
            payload["token"] = self.token
        clock_payload: dict[str, object] = {"mode": self.clock}
        if self.clock == MODE_CLOCK_FROZEN:
            clock_payload.update(DESIGN_INSTANT)
        body = json.dumps(payload, sort_keys=True, ensure_ascii=True)
        clock = json.dumps(clock_payload, sort_keys=True, ensure_ascii=True)
        return (
            "// M6-DESKTOP-P1 — generated by sat_descarga_masiva.desktop.runtime_assets.\n"
            "// Rewritten at launch; the copy in the repo is the static-snapshot default.\n"
            f"window.__SAT_TRANSPORT__ = {body};\n"
            f"window.__SAT_CLOCK__ = {clock};\n"
        )


def stage_runtime_assets(
    dest: Path,
    *,
    transport: TransportConfig,
    source: Path | None = None,
) -> Path:
    """Copy the allowlist into ``dest`` and write the transport config.

    Returns ``dest`` so a caller can write ``staged = stage_runtime_assets(...)`` and
    keep the one path it will later clean up. Every entry is copied (no symlinks, no
    directory trees), which is what makes the staged root *exactly* the allowlist.
    """
    root = DEFAULT_SOURCE_DIR if source is None else source
    missing = tuple(name for name in RUNTIME_ASSETS if not (root / name).is_file())
    if missing:
        raise RuntimeAssetError(missing, root)

    dest.mkdir(parents=True, exist_ok=True)
    for name in RUNTIME_ASSETS:
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, target)

    (dest / TRANSPORT_CONFIG_ASSET).write_text(transport.script(), encoding="utf-8")
    return dest
