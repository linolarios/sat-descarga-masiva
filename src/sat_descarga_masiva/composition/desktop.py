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
from sat_descarga_masiva.application.ports.desktop_dialogs import DirectoryChooser
from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import ScreenProvider
from sat_descarga_masiva.composition.providers.app_state import RealAppStateProvider
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_PERIODS,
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

#: The environment variable naming the installation this launch reports on. It is a
#: **first-run seed** and a test hook, never an override: once a folder is chosen in ``[C]``
#: the saved value wins and this variable is not consulted again.
DATA_ROOT_ENV = "SAT_DESCARGA_DATA_ROOT"

#: The environment variable naming the database file explicitly — an operator override
#: for the one file whose location a deployment may need to choose for itself.
DB_PATH_ENV = "SAT_DESCARGA_DB_PATH"

#: The environment variable naming the directory this installation keeps **its own**
#: configuration in. Set by CI and by a portable install; otherwise the platform's own place
#: for application state.
INSTALL_DIR_ENV = "SAT_DESCARGA_INSTALL_DIR"

#: This application's directory name inside the platform's configuration directory.
APP_DIR_NAME = "sat-descarga"

#: The installation's file names.
DB_FILE_NAME = "sat-descarga.sqlite3"
SETTINGS_FILE_NAME = "configuracion.conf"

_OUTPUT_DIR_NAME = OUTPUT_DIR_NAME


def installation_directory() -> Path:
    """Where this installation keeps ``configuracion.conf`` — **never** under the data root.

    The bootstrap problem this function exists for: the settings file records *which folder*
    holds the taxpayer data, so it cannot live in that folder — a launch that did not already
    know the root could never find the file that tells it. So the file lives at a location that
    is knowable before any choice is made and always answers:

    - ``SAT_DESCARGA_INSTALL_DIR`` when set (CI, a hermetic test, a portable install);
    - ``%APPDATA%\\sat-descarga`` on Windows;
    - ``$XDG_CONFIG_HOME/sat-descarga``, falling back to ``~/.config/sat-descarga``.

    No new dependency: three branches and an environment lookup, in the same explicit style as
    ``desktop/platform_backend.py``. The directory is created lazily on the first save, so
    reading the path is never a write.
    """
    named = os.environ.get(INSTALL_DIR_ENV)
    if named:
        return Path(named).expanduser()
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / APP_DIR_NAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".config"
    return base / APP_DIR_NAME


def settings_path() -> Path:
    """``configuracion.conf`` in the installation directory — the one durable setting file."""
    return installation_directory() / SETTINGS_FILE_NAME


def data_root(saved: str | None = None) -> Path | None:
    """The data folder this launch uses: the saved choice, else the seed, else nothing.

    Order is the whole rule. A folder chosen with the picker is a decision the person made and
    it always wins; ``SAT_DESCARGA_DATA_ROOT`` only seeds a first run (CI, a demo, a test), so
    exporting a different variable can never silently redirect a configured installation. With
    neither, ``None`` is the honest answer and the screens say *no folder chosen yet*.
    """
    stored = (saved or "").strip()
    if stored:
        return Path(stored).expanduser()
    named = os.environ.get(DATA_ROOT_ENV)
    return Path(named).expanduser() if named else None


def database_path(root: Path | None) -> Path | None:
    """The database file for ``root``: an explicit ``SAT_DESCARGA_DB_PATH`` wins, else the root.

    The database follows the chosen folder, so switching folders switches ledgers — which is
    what a person who picks a different data set means. The override names a *file* only: it
    does not imply a root any more, so the two decisions cannot desynchronize.
    """
    named = os.environ.get(DB_PATH_ENV)
    if named:
        return Path(named).expanduser()
    return None if root is None else root / DB_FILE_NAME


def output_directory(root: Path | None) -> Path | None:
    """The ``output/`` folder §11 M4/M5 write into, beside the taxpayer folders."""
    return None if root is None else root / _OUTPUT_DIR_NAME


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
        # The root is read *through the store* on every call, so a folder chosen in ``[C]``
        # is the one the header reports on without a restart.
        data_root=data_root(wiring.settings.values().get("carpeta_datos")),
        selected=lambda: wiring.settings.values().get("cliente"),
        # Said out loud because it is a property of the storage, not a promise: the settings
        # file is what survives a window, and it always exists (the installation directory).
        persistence=(
            PersistenceScope.PERSISTED if wiring.settings.durable else PersistenceScope.SESSION
        ),
    )


def build_screen_provider(
    *, demo: bool = False, dialog: DirectoryChooser | None = None
) -> DesktopScreenProvider:
    """The menu's data source: the real provider, wired with the flows it dispatches to.

    The screens run the application's own use cases; only the external boundaries (the
    SAT gateway, the sleeper, the credential source) are doubled, and only here.

    Two locations, two decisions, and neither is derived from the other:

    - the **installation directory** holds ``configuracion.conf`` — it is knowable before any
      folder is chosen, which is the only way the chosen folder can be remembered;
    - the **data root** is the folder that file names, or the first-run seed; the database and
      ``output/`` follow it, and the root is re-read on every request so a folder chosen in
      ``[C]`` takes effect immediately.

    The concrete type is returned because the caller owns the launch's lifecycle: it closes
    the provider, which is what releases the workspace and the database connection. The cast
    is the composition root acknowledging that it knows what it asked composition for;
    everything above this line still sees only the port.
    """
    if demo:
        # A demo is the one launch that *asks* for the demo's client and the demo's months:
        # both used to arrive by default, which is how a real launch with nothing configured
        # ended up downloading for the build's taxpayer.
        return cast(
            DesktopScreenProvider,
            build_desktop_screen_provider(periods=DEMO_PERIODS, session=True),
        )
    path = settings_path()
    return cast(
        DesktopScreenProvider,
        build_desktop_screen_provider(
            settings_path=path,
            # The seed and the saved choice, read on every request: this callable is what
            # makes a chosen folder the *current* one without a restart.
            root_provider=lambda: data_root(_saved_root(path)),
            data_root=data_root(),
            dialog=dialog,
        ),
    )


def _saved_root(path: Path) -> str | None:
    """The folder a previous launch recorded, read from the installation's own file.

    Read through the store's tolerant parser rather than a second one: a hand-edited or
    truncated file must degrade to "no folder chosen", never to a crash at launch.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() == "carpeta_datos" and value.strip():
            return value.strip()
    return None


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
    # The picker is built before the provider and *resolved* after the window exists: the
    # screen asking for a folder is what opens the dialog, and the host owns the window.
    opened: list[host.Surface] = []
    dialog = host.PywebviewDirectoryChooser(lambda: opened[0].window if opened else None)
    screens = build_screen_provider(demo=demo, dialog=None if demo else dialog)
    try:
        # Everything that can raise comes *after* the provider exists and inside this guard:
        # the launch that created the workspace is the one that removes it, whatever fails
        # next — a settings file, the database, the window, or an exception during the run.
        provider = build_provider(demo=demo, screens=screens)
        progress = screens.progress
        if demo:
            # Only a launch that is *showing* the demo says so; a real one has nothing to warn
            # about, and a warning it printed anyway would teach people to ignore the line.
            print(DEMO_WARNING, file=sys.stderr)
        if DEV_SERVER_FLAG in args:
            # The dev server has no window to open a native dialog on: the picker answers
            # ``directory_unavailable`` there, which is the honest answer for a browser tab.
            return run_dev_server(provider, screens, progress)
        return host.run(
            provider,
            screens=screens,
            progress=progress,
            on_open=opened.append,
        )
    finally:
        # One owner, one lifecycle: the launch that created the workspace is the one that
        # removes it — after the window's loop returned, or after it raised. `close` waits for
        # an operation still in flight, so nothing is deleted out from under a live run.
        screens.close()


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
