"""The frozen downloader's entry point: PyInstaller takes a script, not a module path.

``sat_descarga_masiva.cli.descargar`` is the one start-up path — ``python -m
sat_descarga_masiva.cli.descargar``, the frozen executable and the tests all run the
same ``main``/``run``. This file exists only because ``Analysis`` needs a script.

**Why it still records a crash.** The build is ``console=True``, so a traceback reaches
the terminal — but a *double-clicked* terminal closes with its process, and a person
who just saw a window blink has nothing left to send. So an unexpected death is
written to ``%LOCALAPPDATA%\\sat-descarga\\logs\\descargar-<UTC>.log`` (paths and a
traceback; never a password, a key or a CFDI) and the window is held open so the
message can be read. A clean exit — 0, 1 or 2 from ``run()`` — is not a crash and is
re-raised untouched.

``run()`` already pauses before it returns, so this file pauses only on the path where
``run`` was never reached (a missing dependency raises *at import*).
"""

from __future__ import annotations

import os
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path


def _log_path() -> Path:
    """One file per failed launch, under the per-user local configuration directory."""
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return base / "sat-descarga" / "logs" / f"descargar-{stamp}.log"


def _record_crash() -> None:
    """Write the traceback where a person can find it; printing it stays separate."""
    text = "\nUNHANDLED EXCEPTION\n" + traceback.format_exc()
    if sys.stderr is not None:
        sys.stderr.write(text)
    try:
        log_path = _log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(text, encoding="utf-8")
    except OSError:
        # A diagnostic that cannot write is not the reason the launch failed.
        pass


def _pause() -> None:
    """Hold the window open; a redirected run must not block on a human."""
    try:
        input("Presione ENTER para cerrar…")
    except (EOFError, KeyboardInterrupt):
        return


def _run() -> None:
    """Start the downloader, recording why the launch died — then let it die."""
    try:
        # Late on purpose: a missing dependency raises at import, before any handler here
        # could have recorded it. This is also the import that pulls satcfdi in, through
        # the composition root — never through ``cli/``.
        from sat_descarga_masiva.cli.descargar import run  # noqa: PLC0415 - see docstring
    except BaseException:
        _record_crash()
        _pause()
        raise
    try:
        raise SystemExit(run())
    except SystemExit:
        raise
    except BaseException:
        _record_crash()
        raise


if __name__ == "__main__":
    _run()
