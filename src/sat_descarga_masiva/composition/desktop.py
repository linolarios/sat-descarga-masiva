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

``--ambiente produccion|pruebas`` chooses which SAT service the window talks to, and it is
the **only** place that choice is made: a screen field could point a run at the test service
and still look like a real filing. The default is production, and the demo refuses the flag
because it never talks to SAT at all.

``SAT_DESCARGA_DATA_ROOT`` names the installation whose clients and certificates the
header reports (§7). Unset, the launch has no installation to read — and says exactly
that rather than showing someone else's taxpayer.
"""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import sys
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from sat_descarga_masiva.application.ports.desktop import AppStateProvider, PersistenceScope
from sat_descarga_masiva.application.ports.desktop_dialogs import DirectoryChooser, FileChooser
from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import ScreenProvider
from sat_descarga_masiva.application.ports.progress import ProgressReporter
from sat_descarga_masiva.application.setup import SetupError
from sat_descarga_masiva.composition.providers.app_state import RealAppStateProvider
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_PERIODS,
    CredentialsProbe,
    DesktopScreenProvider,
    DownloadClientFactory,
)
from sat_descarga_masiva.composition.providers.desktop import (
    build_screen_provider as build_desktop_screen_provider,
)
from sat_descarga_masiva.composition.taxpayer_context import TaxpayerContext
from sat_descarga_masiva.desktop import host
from sat_descarga_masiva.desktop.demo import DEMO_WARNING, DemoAppStateProvider
from sat_descarga_masiva.desktop.devserver import serve
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets
from sat_descarga_masiva.facade.client import SatDownloadClient, VersionInfo
from sat_descarga_masiva.infrastructure.client_layout import OUTPUT_DIR_NAME, known_clients
from sat_descarga_masiva.infrastructure.credentials.vault import (
    InMemoryCredentialVault,
    KeyringCredentialVault,
)
from sat_descarga_masiva.infrastructure.runtime import SystemClock, ThreadSleeper
from sat_descarga_masiva.infrastructure.sat.status_consulta import live_status_policy
from sat_descarga_masiva.version import application_version

#: Where a startup that could not settle an interrupted installation says so. The line names the
#: problem code and never a file or a secret: the window still opens, and the run that refuses
#: will say the rest.
_LOGGER = logging.getLogger(__name__)

__all__ = [
    "build_provider",
    "build_screen_provider",
    "live_credentials_probe",
    "live_client_factory",
    "main",
    "run_dev_server",
]

DEV_SERVER_FLAG = "--dev-server"
DEMO_FLAG = "--demo"
AMBIENTE_FLAG = "--ambiente"
USAGE = (
    f"usage: python -m sat_descarga_masiva.composition.desktop "
    f"[{DEV_SERVER_FLAG}] [{DEMO_FLAG}] [{AMBIENTE_FLAG} produccion|pruebas]"
)

#: Which SAT service a launch talks to. A **launcher** decision, never a screen field: a
#: configuration form that could point a run at ``pruebas`` would let a mistaken click spend
#: nothing in production and, worse, let a person believe a real filing ran. The default is
#: the real service, because that is the only reason anybody launches this.
DEFAULT_AMBIENTE = "produccion"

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
        data_root=lambda: data_root(wiring.settings.values().get("carpeta_datos")),
        selected=lambda: wiring.settings.values().get("cliente"),
        # Said out loud because it is a property of the storage, not a promise: the settings
        # file is what survives a window, and it always exists (the installation directory).
        persistence=(
            PersistenceScope.PERSISTED if wiring.settings.durable else PersistenceScope.SESSION
        ),
    )


def live_client_factory(
    ambiente: str, stop: threading.Event | None = None
) -> DownloadClientFactory:
    """The production SAT boundary: **one live session per run**, read from the client's FIEL.

    The ``satcfdi`` import is late, and deliberate: ``composition.downloader`` imports the
    adapter at module level, and a launch that only draws a screen must not pay for it —
    the same reasoning ``cli.descargar`` uses for its own builder.

    Everything the factory needs about a *run* arrives per call: the taxpayer (from the
    context the screen resolved), the installation root (a folder chosen in ``[C]`` is the
    next operation's), and the progress reporter (the one the window polls).
    """

    def build(
        *, context: TaxpayerContext, root: Path, progress: ProgressReporter
    ) -> SatDownloadClient:
        from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see docstring
            build_desktop_client,
        )

        return build_desktop_client(
            data_root=root,
            taxpayer=context.rfc.value,
            environment=ambiente,
            clock=SystemClock(),
            progress=progress,
            application_version=application_version(),
            sleeper=ThreadSleeper(stop),
        )

    return build


def live_credentials_probe() -> CredentialsProbe:
    """The ``[V]`` question about this installation's FIEL, answered without a secret.

    It is **certificate readiness**, and the name says so: the certificate file, the private
    key file beside it, the RFC the certificate declares and its validity window — all public
    data. It never opens the key and never reads the password, so drawing a checkmark in
    ``[V]`` cannot become a login. Whether the key opens, and whether the pair matches, is
    decided when a credential is installed (``[C]``) and again when a run resolves it; both
    refuse with a named problem rather than with a blank panel.
    """

    def probe(root: Path, client: str) -> bool:
        from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see above
            certificate_ready,
        )

        return certificate_ready(data_root=root, taxpayer=client, clock=SystemClock())

    return probe


def _installed_versions() -> VersionInfo:
    """What this build may claim about itself in a §6 manifest — read, never guessed."""
    from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see above
        installed_versions,
    )

    return installed_versions(application_version=application_version())


def build_screen_provider(
    *,
    demo: bool = False,
    dialog: DirectoryChooser | None = None,
    file_dialog: FileChooser | None = None,
    ambiente: str = DEFAULT_AMBIENTE,
    stop: threading.Event | None = None,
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
        # ended up downloading for the build's taxpayer. A demo installs no credentials and
        # reaches no keyring, so its vault is the in-memory one — the boundary, not a fallback.
        return cast(
            DesktopScreenProvider,
            build_desktop_screen_provider(
                periods=DEMO_PERIODS, session=True, vault=InMemoryCredentialVault()
            ),
        )
    path = settings_path()
    # Window startup, before any screen exists: a launch that draws `[V]` or `[D]` reads the
    # FIEL's files, so a half-finished installation is settled first (§7a). It is best effort
    # here — a window that refused to open because a backup file was locked would be worse than
    # a window that says the identity check fails — and the *run* path refuses loudly instead.
    _recover_at_startup(data_root(_saved_root(path)))
    return cast(
        DesktopScreenProvider,
        build_desktop_screen_provider(
            settings_path=path,
            # The seed and the saved choice, read on every request: this callable is what
            # makes a chosen folder the *current* one without a restart.
            root_provider=lambda: data_root(_saved_root(path)),
            data_root=data_root(),
            dialog=dialog,
            file_dialog=file_dialog,
            # "Now" is the system clock in production: the future-month rule must be
            # judged against the real calendar, never a fixed design instant.
            clock=SystemClock(),
            # The one place a password may be kept: the OS keyring (§6a.5, §7a). The credentials
            # section writes through this vault and nowhere else — no file, no settings entry.
            vault=KeyringCredentialVault(),
            # The live boundary, and the two facts about this installation that only
            # composition can answer: what it may claim in a manifest, and what it can prove
            # about the FIEL without spending a secret.
            client_factory=live_client_factory(ambiente, stop),
            versions=_installed_versions(),
            credentials_probe=live_credentials_probe(),
            # §6a: the public per-UUID consulta (no FIEL), throttled by a sleeper that the
            # closing signal can cut short.
            status_policy=live_status_policy(ambiente),
            status_sleeper=ThreadSleeper(stop),
        ),
    )


def _recover_at_startup(root: Path | None) -> None:
    """Settle every interrupted installation under ``root``, before any screen is built.

    Every known taxpayer is asked, not just the selected one: the person may be about to select a
    client whose installation never finished, and settling it when the window opens is cheaper
    than deciding what to do about a mixed identity in the middle of a download.

    A failure is logged and swallowed. The startup's job is to *repair* what it can; a store it
    cannot reach, or a record it cannot read, is a fact the screens will report through the run
    they refuse, not a reason to leave the person without a window.
    """
    if root is None:
        return
    from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see above
        recover_pending_credentials,
    )

    try:
        recover_pending_credentials(
            data_root=root, taxpayers=known_clients(root), vault=KeyringCredentialVault()
        )
    except SetupError as error:
        _LOGGER.warning(
            "no se pudo recuperar una instalación de credenciales: %s", error.problem.value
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
    parsed = _split_ambiente(args)
    if parsed is None:
        print(
            f"desktop: {AMBIENTE_FLAG} necesita un valor (produccion o pruebas)\n{USAGE}",
            file=sys.stderr,
        )
        return 2
    flags, ambiente = parsed
    unknown = [arg for arg in flags if arg not in (DEV_SERVER_FLAG, DEMO_FLAG)]
    if unknown:
        print(f"desktop: unknown argument(s) {unknown}\n{USAGE}", file=sys.stderr)
        return 2

    demo = DEMO_FLAG in args
    if demo and ambiente != DEFAULT_AMBIENTE:
        # A demo draws screens against a scripted boundary; naming a SAT environment there
        # would suggest a launch that talks to SAT can ask for one, which it cannot.
        print(
            f"desktop: {AMBIENTE_FLAG} no aplica a {DEMO_FLAG}: un demo no habla con el SAT",
            file=sys.stderr,
        )
        return 2
    # The picker is built before the provider and *resolved* after the window exists: the
    # screen asking for a folder (or a FIEL file) is what opens the dialog, and the host owns
    # the window. One object, both questions: it implements the folder and the file picker.
    opened: list[host.Surface] = []
    dialog = host.PywebviewDirectoryChooser(lambda: opened[0].window if opened else None)
    picker: DirectoryChooser = dialog
    files: FileChooser = dialog
    closing = threading.Event()
    screens = build_screen_provider(
        demo=demo,
        dialog=None if demo else picker,
        file_dialog=None if demo else files,
        ambiente=ambiente,
        stop=closing,
    )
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
        # an operation still in flight, so nothing is deleted out from under a live run. A run
        # waiting on SAT is told to stop first: otherwise `close` waits out its timeout and the
        # process stays alive behind a window that is already gone.
        closing.set()
        screens.close()


def _split_ambiente(args: Sequence[str]) -> tuple[list[str], str] | None:
    """Separate ``--ambiente <value>`` from the flags, or refuse the argv.

    ``None`` means the argv cannot be honoured: the flag with no value, or a value that is not
    an environment this build can reach. The vocabulary is *asked of* ``composition.downloader``
    rather than restated here, so a launch can never accept a word the wiring would refuse.
    """
    if AMBIENTE_FLAG not in args:
        return list(args), DEFAULT_AMBIENTE
    index = list(args).index(AMBIENTE_FLAG)
    following = list(args)[index + 1 : index + 2]
    if not following or following[0] in (DEV_SERVER_FLAG, DEMO_FLAG, AMBIENTE_FLAG):
        return None
    value = following[0]
    rest = [arg for position, arg in enumerate(args) if position not in (index, index + 1)]
    if value not in _ambientes():
        return None
    return rest, value


def _ambientes() -> tuple[str, ...]:
    """The environment words this build can wire, from the module that maps them."""
    from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see live factory
        ENVIRONMENTS,
    )

    return tuple(ENVIRONMENTS)


if __name__ == "__main__":  # pragma: no cover - process entry point
    _code = main()
    # `main` has already closed the window, the workspace and the screens by now. What can
    # still be alive is a pywebview thread that is not a daemon: the bridge call that asked
    # to close ends the GUI loop from inside itself, and the toolkit then waits forever in
    # `evaluate_js` for a loop that no longer exists — so `threading._shutdown` never
    # returns and the terminal stays held behind a window that is gone. Flush and leave.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_code)
