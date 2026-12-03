"""Composition root for the desktop surface: the one place a surface is launched.

``desktop/`` never builds a provider and never imports this module; the dependency
direction is ``application ← desktop ← composition`` and it holds because the arrow
is enforced by a boundary test rather than by good intentions.

**The state is the application's, the demo is a flag.** ``build_provider()`` returns the
real read model — the taxpayer the installation holds and the certificate it can see —
and ``--demo`` is the only way to get the P0 mock's facts instead. A production launch
that cannot read the state says so; it never falls back to ``ACME SA DE CV``.

Three modes:

- **native** (default) — a pywebview window over a temporary staging root;
- **``--dev-server``** — the same staged page over loopback HTTP, which is what the
  browser E2E test drives and what a person uses to work on the page;
- **``--demo``** — the demo provider, announced on stderr, for tests and for looking at
  the design without an installation to read.

``SAT_DESCARGA_DATA_ROOT`` names the installation whose clients and certificates the
header reports (§7). Unset, the launch has no installation to read — and says exactly
that rather than showing someone else's taxpayer.
"""

from __future__ import annotations

import os
import secrets
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from sat_descarga_masiva.application.ports.desktop import AppStateProvider
from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import ScreenProvider
from sat_descarga_masiva.composition.providers.app_state import RealAppStateProvider
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
)
from sat_descarga_masiva.composition.providers.desktop import (
    build_screen_provider as build_desktop_screen_provider,
)
from sat_descarga_masiva.desktop import host
from sat_descarga_masiva.desktop.demo import DEMO_WARNING, DemoAppStateProvider
from sat_descarga_masiva.desktop.devserver import serve
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets
from sat_descarga_masiva.infrastructure.runtime import SystemClock

__all__ = ["build_provider", "build_screen_provider", "main", "run_dev_server"]

DEV_SERVER_FLAG = "--dev-server"
DEMO_FLAG = "--demo"
USAGE = (
    f"usage: python -m sat_descarga_masiva.composition.desktop [{DEV_SERVER_FLAG}] [{DEMO_FLAG}]"
)

#: The environment variable naming the installation the header reports (§7).
DATA_ROOT_ENV = "SAT_DESCARGA_DATA_ROOT"


def data_root() -> Path | None:
    """The installation this launch reports on, or ``None`` when it was not named.

    ``None`` is a fact and not a default: a header that guessed a directory would
    announce a taxpayer nobody configured.
    """
    named = os.environ.get(DATA_ROOT_ENV)
    return Path(named).expanduser() if named else None


def build_provider(
    *, demo: bool = False, screens: DesktopScreenProvider | None = None
) -> AppStateProvider:
    """The application, as this surface sees it — real by default, demo only on request.

    The real provider reads the profiles and settings of the *same* screen provider the
    menu dispatches to, so a taxpayer onboarded by ``[P]`` or selected in ``[C]`` is the
    one the header names. Certificate validity is judged against the system clock: a
    design instant is fine for a stamp and wrong for an expiry date.
    """
    if demo:
        return DemoAppStateProvider()
    wiring = screens if screens is not None else build_screen_provider()
    return RealAppStateProvider(
        profiles=wiring.profiles,
        clock=SystemClock(),
        data_root=data_root(),
        selected=lambda: wiring.settings.values().get("cliente"),
    )


def build_screen_provider() -> DesktopScreenProvider:
    """The menu's data source: the real provider, wired with the flows it dispatches to.

    The screens run the application's own use cases; only the external boundaries (the
    SAT gateway, the sleeper, the credential source) are doubled, and only here. P2
    replaces the scripted gateway with the live one and nothing above this line changes.

    The concrete type is returned because the caller owns the launch's lifecycle: it closes
    the provider, which is what releases the directory the retained originals live in. The
    cast is the composition root acknowledging that it knows what it asked composition for;
    everything above this line still sees only the port.
    """
    return cast(DesktopScreenProvider, build_desktop_screen_provider())


def run_dev_server(
    provider: AppStateProvider,
    screens: ScreenProvider | None = None,
    progress: ProgressChannel | None = None,
) -> int:
    """Serve the staged surface on loopback until it is shut down, then clean up."""
    token = secrets.token_urlsafe(24)
    staging_root = Path(tempfile.mkdtemp(prefix="sat-desktop-dev-"))
    try:
        staged = stage_runtime_assets(
            staging_root,
            transport=TransportConfig.http(base="/api", token=token),
        )
        handle = serve(provider, staged_dir=staged, token=token, screens=screens, progress=progress)
        print(f"desktop: dev server on http://127.0.0.1:{handle.port}/", file=sys.stderr)
        try:
            handle.wait()
        finally:
            handle.close()
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    flags = (DEV_SERVER_FLAG, DEMO_FLAG)
    unknown = [arg for arg in args if arg not in flags]
    if unknown:
        print(f"desktop: unknown argument(s) {unknown}\n{USAGE}", file=sys.stderr)
        return 2

    demo = DEMO_FLAG in args
    screens = build_screen_provider()
    provider = build_provider(demo=demo, screens=screens)
    progress = screens.progress
    if demo:
        # Only a launch that is *showing* the demo says so; a real one has nothing to warn
        # about, and a warning it printed anyway would teach people to ignore the line.
        print(DEMO_WARNING, file=sys.stderr)
    try:
        if DEV_SERVER_FLAG in args:
            return run_dev_server(provider, screens, progress)
        return host.run(provider, screens=screens, progress=progress)
    finally:
        # One owner, one lifecycle: the launch that created the workspace is the one that
        # removes it — after the window's loop returned, or after it raised. `close` waits for
        # an operation still in flight, so nothing is deleted out from under a live run.
        screens.close()


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
