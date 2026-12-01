"""Composition root for the desktop surface: the one place a surface is launched.

``desktop/`` never builds a provider and never imports this module; the dependency
direction is ``application ← desktop ← composition`` and it holds because the arrow
is enforced by a boundary test rather than by good intentions.

P1 builds the demo provider. P2 changes ``build_provider()`` and nothing else here:
a facade-backed provider is constructed in ``composition``, so the adapter keeps
knowing only the port.

Two modes:

- **native** (default) — a pywebview window over a temporary staging root;
- **``--dev-server``** — the same staged page over loopback HTTP, which is what the
  browser E2E test drives and what a person uses to work on the page.

Both announce the demo provider on stderr. A window that looks real and does nothing
must say so out loud.
"""

from __future__ import annotations

import secrets
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from sat_descarga_masiva.application.ports.desktop import AppStateProvider
from sat_descarga_masiva.desktop import host
from sat_descarga_masiva.desktop.demo import DEMO_WARNING, DemoAppStateProvider
from sat_descarga_masiva.desktop.devserver import serve
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets

__all__ = ["build_provider", "main", "run_dev_server"]

DEV_SERVER_FLAG = "--dev-server"
USAGE = f"usage: python -m sat_descarga_masiva.composition.desktop [{DEV_SERVER_FLAG}]"


def build_provider() -> AppStateProvider:
    """The application, as this surface sees it. P2 swaps this body, nothing else."""
    return DemoAppStateProvider()


def run_dev_server(provider: AppStateProvider) -> int:
    """Serve the staged surface on loopback until it is shut down, then clean up."""
    token = secrets.token_urlsafe(24)
    staging_root = Path(tempfile.mkdtemp(prefix="sat-desktop-dev-"))
    try:
        staged = stage_runtime_assets(
            staging_root,
            transport=TransportConfig.http(base="/api", token=token),
        )
        handle = serve(provider, staged_dir=staged, token=token)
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
    unknown = [arg for arg in args if arg != DEV_SERVER_FLAG]
    if unknown:
        print(f"desktop: unknown argument(s) {unknown}\n{USAGE}", file=sys.stderr)
        return 2

    provider = build_provider()
    print(DEMO_WARNING, file=sys.stderr)
    if DEV_SERVER_FLAG in args:
        return run_dev_server(provider)
    return host.run(provider)


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
