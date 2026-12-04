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

from sat_descarga_masiva.application.ports.desktop import AppStateProvider, PersistenceScope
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
from sat_descarga_masiva.infrastructure.client_layout import OUTPUT_DIR_NAME
from sat_descarga_masiva.infrastructure.runtime import SystemClock

__all__ = ["build_provider", "build_screen_provider", "main", "run_dev_server"]

DEV_SERVER_FLAG = "--dev-server"
DEMO_FLAG = "--demo"
USAGE = (
    f"usage: python -m sat_descarga_masiva.composition.desktop [{DEV_SERVER_FLAG}] [{DEMO_FLAG}]"
)

#: The environment variable naming the installation the header reports (§7).
DATA_ROOT_ENV = "SAT_DESCARGA_DATA_ROOT"

#: The environment variable naming the database file explicitly — an operator override
#: for the one file whose location a deployment may need to choose for itself.
DB_PATH_ENV = "SAT_DESCARGA_DB_PATH"

#: The installation's file names, all relative to :func:`storage_directory`.
DB_FILE_NAME = "sat-descarga.sqlite3"
SETTINGS_FILE_NAME = "configuracion.conf"


def data_root() -> Path | None:
    """The installation this launch reports on, or ``None`` when it was not named.

    ``None`` is a fact and not a default: a header that guessed a directory would
    announce a taxpayer nobody configured.
    """
    named = os.environ.get(DATA_ROOT_ENV)
    return Path(named).expanduser() if named else None


def storage_directory() -> Path | None:
    """The one directory this launch keeps durable state in, or ``None`` for a session.

    One resolver, because three paths must agree: the database, ``configuracion.conf`` and
    ``output/`` are three halves of one decision, and deriving them independently is how a
    launch ends up with a durable database and session-only settings — reporting itself as
    persistent while quietly forgetting the configuration.

    ``SAT_DESCARGA_DATA_ROOT`` names it (§7: the folder a person configured). Failing that,
    an explicitly named database file names it by implication — its parent directory — so an
    operator override cannot desynchronize the other two. Neither set: ``None``, and this
    launch persists nothing.
    """
    named = os.environ.get(DATA_ROOT_ENV)
    if named:
        return Path(named).expanduser()
    database = os.environ.get(DB_PATH_ENV)
    if database:
        return Path(database).expanduser().parent
    return None


def database_path() -> Path | None:
    """The database file, or ``None`` when this launch keeps nothing.

    An explicit ``SAT_DESCARGA_DB_PATH`` wins (that is what *explicit* means); otherwise the
    file is :data:`DB_FILE_NAME` inside :func:`storage_directory`.
    """
    named = os.environ.get(DB_PATH_ENV)
    if named:
        return Path(named).expanduser()
    directory = storage_directory()
    return None if directory is None else directory / DB_FILE_NAME


def settings_path() -> Path | None:
    """``configuracion.conf`` beside the database, so a saved setting outlives the window."""
    directory = storage_directory()
    return None if directory is None else directory / SETTINGS_FILE_NAME


def output_directory() -> Path | None:
    """The ``output/`` folder §11 M4/M5 write into, under the same directory as the rest."""
    directory = storage_directory()
    return None if directory is None else directory / OUTPUT_DIR_NAME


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
    persisted = database_path() is not None
    return RealAppStateProvider(
        profiles=wiring.profiles,
        clock=SystemClock(),
        data_root=data_root(),
        selected=lambda: wiring.settings.values().get("cliente"),
        # Said out loud because it is a property of the storage, not a promise: a launch
        # with a database says its state survives, and one without says it does not.
        persistence=PersistenceScope.PERSISTED if persisted else PersistenceScope.SESSION,
    )


def build_screen_provider(*, demo: bool = False) -> DesktopScreenProvider:
    """The menu's data source: the real provider, wired with the flows it dispatches to.

    The screens run the application's own use cases; only the external boundaries (the
    SAT gateway, the sleeper, the credential source) are doubled, and only here. P2
    replaces the scripted gateway with the live one and nothing above this line changes.

    The storage comes from :func:`storage_directory`, so the database, the configuration file
    and the reports all follow the same decision. A ``--demo`` launch asks for none of them:
    it shows a drawing, keeps nothing, and writes its reports into the workspace it removes
    when the window closes.

    The concrete type is returned because the caller owns the launch's lifecycle: it closes
    the provider, which is what releases the directory the retained originals live in — and
    the database connection. The cast is the composition root acknowledging that it knows
    what it asked composition for; everything above this line still sees only the port.
    """
    if demo:
        return cast(DesktopScreenProvider, build_desktop_screen_provider())
    return cast(
        DesktopScreenProvider,
        build_desktop_screen_provider(
            db_path=database_path(),
            settings_path=settings_path(),
            output_dir=output_directory(),
            # The installation whose client folders are the choices in ``[C]`` and whose
            # selection every screen resolves per request: the same directory the header
            # reads, so the two cannot name different taxpayers.
            data_root=data_root(),
        ),
    )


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
    screens = build_screen_provider(demo=demo)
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
