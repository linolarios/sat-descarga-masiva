"""The frozen entry point: PyInstaller needs a script, not a module path.

``sat_descarga_masiva.composition.desktop:main`` is the one launcher — the same function
``python -m sat_descarga_masiva.composition.desktop`` runs — so the frozen build does not
grow a second start-up path that could drift from the one the tests and `make desktop-smoke`
exercise. This file exists only because ``Analysis`` takes a script and a package module is
not one.

**Why the log.** The build is windowed (``console=False``), so an exception raised while
starting up has exactly one place to go: a modal "Unhandled exception in script" dialog with
the process left alive behind it. Nothing on disk, nothing on stderr, nothing a smoke test
can read — which is why a frozen-only failure reports as "the debugging port never opened".
So this file records *why* a launch died before it re-raises:

- to ``%APPDATA%\\sat-descarga\\logs\\startup-<UTC>.log`` — the one location that is writable
  with the program under ``Program Files``, and deliberately **not** the installation
  directory (``SAT_DESCARGA_INSTALL_DIR``): a diagnostic must not move with an override that
  only this build's CI sets, or the CI log would land where nothing looks for it;
- facts **and** traceback in one file. The path is computed once here and passed down, never
  recomputed from a second timestamp that could split them across two files;
- the facts are written *before* the package is imported, so they survive a native crash too
  (an access violation inside WebView2 or clr leaves no Python traceback behind);
- paths, booleans and counts only — never credentials, private keys or CFDI contents.

The launcher import is late for that same reason: a missing ``Python.Runtime`` or WebView2
assembly raises *at import*, before any module-level code here could have recorded it. A clean
exit (``SystemExit`` from ``main()``, including ``0``) passes through untouched — only an
unexpected death is logged as a crash — and the exception is always re-raised, so the failure
surfaces exactly as it did before.
"""

from __future__ import annotations

import os
import sys
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

#: This application's directory inside the platform's configuration directory. Repeated from
#: ``composition.desktop`` on purpose: importing that module is the thing this file has to be
#: able to survive.
APP_DIR_NAME: Final[str] = "sat-descarga"

#: The subdirectory the startup logs live in.
LOG_DIR_NAME: Final[str] = "logs"

#: The overrides a launch may be started with, reported as set-or-unset. Their *values* are
#: paths, not secrets: naming them is what tells "the app read an installation I did not
#: expect" from "the app read the seeded one".
INSTALL_DIR_ENV: Final[str] = "SAT_DESCARGA_INSTALL_DIR"
DATA_ROOT_ENV: Final[str] = "SAT_DESCARGA_DATA_ROOT"
DB_PATH_ENV: Final[str] = "SAT_DESCARGA_DB_PATH"
LAUNCH_DIR_ENV: Final[str] = "SAT_DESCARGA_LAUNCH_DIR"


def _configuration_directory() -> Path:
    """The Windows per-user configuration directory, computed without importing the package.

    ``composition.desktop.installation_directory`` is the application's answer, but this file
    must answer even when that module cannot be imported — so it mirrors the ``%APPDATA%``
    branch and stops there. The fallback is Windows' own default location, for the launch that
    inherited a stripped environment.
    """
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / APP_DIR_NAME


def _log_path() -> Path:
    """One path per launch. Called once, so facts and traceback cannot land in two files."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return _configuration_directory() / LOG_DIR_NAME / f"startup-{stamp}.log"


def _probe(make_line: Callable[[], str]) -> list[str]:
    """Run one probe; a probe that raises becomes a line saying so, never a second failure.

    The argument is a *callable* rather than a label because a probe that answers "what is
    there" and one that answers "why I could not look" are the same line of evidence.
    ``getattr`` for the name: ``Callable`` has no ``__name__``, and a lambda would say
    ``<lambda>`` anyway, so the fallback is the honest answer for both.
    """
    try:
        return [make_line()]
    except Exception as error:  # a probe must never become the failure it describes
        return [f"  {getattr(make_line, '__name__', 'probe')}: raised {error!r}"]


def _environment_line(name: str) -> str:
    """One override, named whether or not it is set."""
    value = os.environ.get(name)
    return f"{name}: {value if value else '(unset)'}"


def _runtime_asset_lines() -> list[str]:
    """Where the page actually came from, probed against the package, not the working directory.

    ``RUNTIME_ASSETS`` are names relative to ``_assets/``, so ``os.path.exists(name)`` would ask
    about the current directory and answer "missing" for every one of them. Each is joined to
    ``RUNTIME_ASSETS_DIR``; ``default_source()`` is a ``Traversable`` and is asked as one, with
    ``is_dir()`` and ``iterdir()``.
    """
    from sat_descarga_masiva.desktop.runtime_assets import (  # noqa: PLC0415 - see docstring
        RUNTIME_ASSETS,
        RUNTIME_ASSETS_DIR,
        default_source,
    )

    def directory_line() -> str:
        return f"runtime assets dir: {RUNTIME_ASSETS_DIR} (is_dir={RUNTIME_ASSETS_DIR.is_dir()})"

    def presence_line() -> str:
        states = ", ".join(
            f"{name}={'present' if (RUNTIME_ASSETS_DIR / name).is_file() else 'MISSING'}"
            for name in RUNTIME_ASSETS
        )
        return f"runtime assets: {states}"

    def source_line() -> str:
        source = default_source()
        entries = sorted(child.name for child in source.iterdir())
        return f"default source: {source} (is_dir={source.is_dir()}, entries={entries})"

    return [*_probe(directory_line), *_probe(presence_line), *_probe(source_line)]


def _facts() -> list[str]:
    """Everything a startup report can honestly say before the application exists."""
    lines = [
        "sat-descarga startup",
        f"when: {datetime.now(UTC).isoformat()}",
        f"frozen: {bool(getattr(sys, 'frozen', False))}",
        f"executable: {sys.executable}",
        f"meipass: {getattr(sys, '_MEIPASS', '(none)')}",
        f"appdata: {os.environ.get('APPDATA', '(unset)')}",
        _environment_line(INSTALL_DIR_ENV),
        _environment_line(DATA_ROOT_ENV),
        _environment_line(DB_PATH_ENV),
        _environment_line(LAUNCH_DIR_ENV),
    ]

    def cwd_line() -> str:
        return f"cwd: {os.getcwd()}"

    lines += _probe(cwd_line)
    lines += _runtime_asset_lines()
    return lines


def _write_facts(log_path: Path, lines: list[str]) -> None:
    """Write the facts once. A diagnostic that cannot write is not why the launch failed."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def _append_traceback(log_path: Path) -> None:
    """Append the exception to the same file, and say it on stderr when there is one.

    A windowed PyInstaller build sets ``sys.stderr`` to ``None``; an unguarded write would raise
    inside the handler and replace the traceback this file exists to keep.
    """
    text = "\nUNHANDLED EXCEPTION\n" + traceback.format_exc()
    if sys.stderr is not None:
        sys.stderr.write(text)
    try:
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(text)
    except OSError:
        pass


#: The names ``AppMutex`` in ``installer.iss`` watches. Both are claimed: ``Global\`` is what the
#: elevated installer sees when the application runs as a normal user, and the plain name is the
#: one a machine that denies ``SeCreateGlobalPrivilege`` still lets this process create.
INSTANCE_MUTEX_NAMES: Final[tuple[str, ...]] = (
    "Global\\SatCfdiContabilidad-7B0E4C1D",
    "SatCfdiContabilidad-7B0E4C1D",
)

#: The handles stay referenced for the life of the process: Windows frees a mutex when its
#: owner exits, and a handle that was garbage-collected would release it while the app runs.
_INSTANCE_MUTEXES: list[object] = []


def _claim_instance_mutex(kernel32: Any = None, platform: str = sys.platform) -> int:
    """Claim the names the installer watches, so it can tell the application is running.

    Returns how many were created. Never raises and never blocks the launch: a name the system
    refuses is skipped, because ``CloseApplications`` still covers files in use and the mutex is
    the reliable signal, not the only one. ``kernel32`` and ``platform`` are parameters so the
    behaviour can be tested off Windows.
    """
    if platform != "win32":
        return 0
    try:
        if kernel32 is None:
            import ctypes  # noqa: PLC0415 - Windows only

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined,unused-ignore]
        claimed = 0
        for name in INSTANCE_MUTEX_NAMES:
            handle = kernel32.CreateMutexW(None, False, name)
            if handle:
                _INSTANCE_MUTEXES.append(handle)
                claimed += 1
        return claimed
    except Exception:  # a launch must never die because of the installer's courtesy
        return 0


def _run() -> None:
    """Start the launcher, recording why the launch died — then let it die."""
    _claim_instance_mutex()
    log_path = _log_path()
    _write_facts(log_path, _facts())
    try:
        from sat_descarga_masiva.composition.desktop import main  # noqa: PLC0415 - see docstring

        raise SystemExit(main())
    except SystemExit:
        # A clean exit — 0 from the window loop, 2 from a bad argument — is not a crash.
        raise
    except BaseException:
        _append_traceback(log_path)
        raise


if __name__ == "__main__":
    _run()
