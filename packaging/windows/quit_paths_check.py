"""Both quit paths of the smoke test, checked without Windows.

The smoke test hung on the runner after it posted ``WM_CLOSE``, and the reason was the *target*,
not the application: ``close_window`` messaged the first top-level window of the process, and a
WinForms process owns infrastructure windows besides its form, so the message went somewhere that
ignores it — indistinguishable from "the application ignores the X".

This check reproduces that shape on any machine. Win32 is faked (the decoy window is listed first,
exactly like the parking window), CDP is faked, and the seven properties that matter are
asserted:

1. a launch that exits before exposing a page fails immediately, naming the exit code and the
   windows it owned — never a 90 s wait for a port that cannot open;
2. ``close_window`` messages the form, never the decoy;
3. with no form at all it fails, names the title it wanted, and lists what it found — posting
   nothing;
4. ``quit_via="key"`` dispatches the Salir key and sends no window message;
5. ``quit_via="close"`` sends ``WM_CLOSE`` to the form and does not press Salir;
6. an application that takes the gesture and never leaves is reported with the gesture, the
   timeline, the bridge's own answer and every window of the process — because the Windows run
   that started this file only ever said "did not exit after the Salir key (S)", and that
   sentence cannot tell the four possible failures apart;
7. a launch that died before the window existed carries the frozen entry point's own startup log
   — facts and traceback — next to the port failure, because the real exception used to sit
   unread in a modal dialog while the report said only "WebView2 never exposed a page".

Run ``python packaging\\windows\\quit_paths_check.py``. Exit code 0 means all seven hold.
"""

from __future__ import annotations

import ctypes
import json
import shutil
import sys
import tempfile
import types
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:  # websocket-client is a CI dependency; the check itself never opens a socket
    import websocket  # noqa: F401
except ImportError:
    sys.modules.setdefault("websocket", types.ModuleType("websocket"))

import smoke_test  # noqa: E402

#: The real readiness poll, saved before ``install_fakes`` replaces it: the fail-fast check
#: below is about the *real* one, not the fake.
REAL_TARGET = smoke_test._target  # noqa: SLF001 - the seam under test

if not hasattr(ctypes, "WINFUNCTYPE"):  # Windows-only in ctypes
    ctypes.WINFUNCTYPE = ctypes.CFUNCTYPE  # type: ignore[attr-defined]

#: Two processes: one that has the form (listed second), one with infrastructure windows only.
FORM_PID = 4001
NO_FORM_PID = 4002
PARKING_HWND = 100
FORM_HWND = 200
WINDOWS: list[dict[str, Any]] = [
    {"hwnd": PARKING_HWND, "pid": FORM_PID, "title": "", "cls": "WindowsFormsParkingWindow"},
    {"hwnd": FORM_HWND, "pid": FORM_PID, "title": smoke_test.WINDOW_TITLE, "cls": "WindowsForms10"},
    {"hwnd": 300, "pid": NO_FORM_PID, "title": "", "cls": "WindowsFormsParkingWindow"},
]
BY_HWND = {entry["hwnd"]: entry for entry in WINDOWS}
POSTED: list[tuple[int, int]] = []


class FakeUser32:
    """Just enough of user32 for the smoke test's window helpers."""

    def EnumWindows(self, callback: Any, _param: int) -> int:  # noqa: N802 - Win32 name
        for entry in WINDOWS:
            callback(entry["hwnd"], 0)
        return 1

    def GetWindowThreadProcessId(self, hwnd: int, out: Any) -> int:  # noqa: N802
        out._obj.value = BY_HWND[hwnd]["pid"]
        return 1

    def IsWindowVisible(self, hwnd: int) -> int:  # noqa: N802
        return 1

    def GetWindowTextW(self, hwnd: int, buffer: Any, _size: int) -> int:  # noqa: N802
        buffer.value = BY_HWND[hwnd]["title"]
        return len(buffer.value)

    def GetClassNameW(self, hwnd: int, buffer: Any, _size: int) -> int:  # noqa: N802
        buffer.value = BY_HWND[hwnd]["cls"]
        return len(buffer.value)

    def PostMessageW(self, hwnd: int, message: int, _w: int, _l: int) -> int:  # noqa: N802
        POSTED.append((hwnd, message))
        return 1


class FakeProcess:
    """A launched application that either leaves at once or never leaves at all."""

    def __init__(self, pid: int, *, alive: bool = False) -> None:
        self.pid = pid
        self.alive = alive
        self.returncode: int | None = None if alive else 0
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return 0 if self.returncode is None else self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


#: What the page answers to the probe that goes out after the quit gesture, once the bridge
#: has claimed the close: ``request_shutdown`` turns every later call into ``BRIDGE_CLOSED``.
BRIDGE_CLOSED_PING = {"id": "smoke-after-quit", "ok": False, "error": {"code": "BRIDGE_CLOSED"}}
EXIT_ANSWER = {"id": "smoke-preflight", "ok": True, "result": {"action": "exit"}}
PAGE_STATE = json.dumps(
    {
        "bridge": "ready",
        "mode": "pywebview",
        "status": "SISTEMA LISTO",
        "screen": None,
        "ping": BRIDGE_CLOSED_PING,
    }
)


class FakeDevTools:
    """Records every expression the smoke test evaluates, and answers the three it reads."""

    instances: list[FakeDevTools] = []

    def __init__(self, _url: str) -> None:
        self.expressions: list[str] = []
        FakeDevTools.instances.append(self)

    def close(self) -> None:
        pass

    def eval(self, expression: str) -> Any:
        self.expressions.append(expression)
        if "status-label" in expression:  # the page-state read
            return PAGE_STATE
        if "__smokeExit" in expression:  # the pre-flight contract probe
            return EXIT_ANSWER
        return None

    def try_eval(self, expression: str, *, timeout: float = 3.0) -> Any:
        return self.eval(expression)

    def wait_for(self, expression: str, *, timeout: float = 60.0) -> Any:
        self.expressions.append(expression)
        if "__smokeExit" in expression:
            return EXIT_ANSWER
        return "ready"


def install_fakes() -> None:
    """Point the smoke test at the fakes, leaving its own logic untouched."""
    ctypes.windll = types.SimpleNamespace(user32=FakeUser32())  # type: ignore[attr-defined]
    smoke_test._target = lambda port, *, process=None: {  # type: ignore[assignment]
        "webSocketDebuggerUrl": "ws://fake"
    }
    smoke_test._observe_surface = lambda dt, *, expect_selected: {}  # type: ignore[assignment]
    smoke_test.DevTools = FakeDevTools  # type: ignore[assignment]
    smoke_test._free_port = lambda: 9222  # type: ignore[assignment]
    smoke_test.subprocess.Popen = lambda *a, **k: FakeProcess(FORM_PID)  # type: ignore[assignment]
    # The real delay is a courtesy to a live application; nothing asserted here depends on it.
    smoke_test.PING_AFTER = 0.0


def quit_via(mode: str) -> tuple[bool, str]:
    """Run one quit path; returns (assertion held, what it did)."""
    POSTED.clear()
    FakeDevTools.instances.clear()
    seen = smoke_test.run_app(
        Path("SAT-Descarga-Masiva.exe"),
        data_root=Path("datos"),
        appdata=Path("appdata"),
        expect_selected=False,
        quit_via=mode,
    )
    pressed = any('key:"S"' in text for text in FakeDevTools.instances[-1].expressions)
    if mode == "key":
        held = pressed and POSTED == [] and seen["quit"] == "key"
        return held, f"pressed Salir={pressed} posted={POSTED}"
    held = not pressed and POSTED == [(FORM_HWND, smoke_test.WM_CLOSE)]
    return held, f"pressed Salir={pressed} posted={POSTED}"


def stuck_app(mode: str) -> str:
    """The report for an application that takes the gesture and never leaves.

    This is the shape the Windows run actually produced: one sentence, "did not exit after the
    Salir key (S)", and no way to tell which layer held on. The report must now carry the
    timeline, the bridge's own answer, and every window the process owned.
    """
    devtools = FakeDevTools("ws://fake")
    try:
        smoke_test._await_exit(
            devtools, FakeProcess(FORM_PID, alive=True), quit_via=mode, timeout=0.4
        )
    except smoke_test.SmokeFailure as failure:
        return str(failure)
    return "(no failure raised)"


def crash_report() -> str:
    """The report for a launch that died before the window existed.

    The Windows run produced one sentence — "WebView2 never exposed a page" — while the real
    exception sat unread in an "Unhandled exception in script" dialog. The report must carry the
    frozen entry point's own log, facts and traceback included, next to the port failure.
    """
    scratch = Path(tempfile.mkdtemp(prefix="sat-crash-"))
    appdata = scratch / "appdata"
    logs = appdata.joinpath(*smoke_test.STARTUP_LOG_PARTS)
    logs.mkdir(parents=True)
    name = "startup-20261204T101500000000Z.log"
    (logs / name).write_text(
        "sat-descarga startup\nfrozen: True\nassets: index.html=present\n"
        "\nUNHANDLED EXCEPTION\n"
        "Traceback (most recent call last):\n"
        '  File "entry.py", line 1, in <module>\n'
        "ImportError: cannot import name 'clr'\n",
        encoding="utf-8",
    )

    def never_exposes(port: int, *, process: Any = None, timeout: float = 90.0) -> Any:
        state = "still running"
        raise smoke_test.SmokeFailure(f"WebView2 never exposed a page on port {port} ({state})")

    real_target, real_popen = smoke_test._target, smoke_test.subprocess.Popen
    smoke_test._target = never_exposes
    smoke_test.subprocess.Popen = lambda *a, **k: FakeProcess(FORM_PID, alive=True)
    try:
        smoke_test.run_app(
            Path("SAT-Descarga-Masiva.exe"),
            data_root=scratch / "datos",
            appdata=appdata,
            expect_selected=False,
        )
    except smoke_test.SmokeFailure as failure:
        return str(failure)
    finally:
        smoke_test._target, smoke_test.subprocess.Popen = real_target, real_popen
        shutil.rmtree(scratch, ignore_errors=True)
    return "(no failure raised)"


def main() -> int:
    install_fakes()
    results: list[tuple[str, bool, str]] = []

    try:
        REAL_TARGET(1, process=FakeProcess(FORM_PID), timeout=0.2)
    except smoke_test.SmokeFailure as failure:
        message = str(failure)
        results.append(
            (
                "a launch that exits early fails at once, naming its exit code",
                "exited with 0" in message and "windows:" in message,
                message,
            )
        )
    else:
        results.append(("a launch that exits early fails at once", False, "no failure raised"))

    POSTED.clear()
    smoke_test.close_window(FORM_PID, timeout=2)
    results.append(
        (
            "close_window messages the form, not the parking window",
            POSTED == [(FORM_HWND, smoke_test.WM_CLOSE)],
            f"posted={POSTED}",
        )
    )

    POSTED.clear()
    try:
        smoke_test.close_window(NO_FORM_PID, timeout=0.1)
    except smoke_test.SmokeFailure as failure:
        message = str(failure)
        found_the_reason = (
            smoke_test.WINDOW_TITLE in message and "WindowsFormsParkingWindow" in message
        )
        results.append(
            (
                "no form: fails naming the title, lists what it found, posts nothing",
                found_the_reason and not POSTED,
                message,
            )
        )
    else:
        results.append(("no form: fails", False, "no failure raised"))

    for mode in ("key", "close"):
        held, detail = quit_via(mode)
        results.append((f'quit_via="{mode}" behaves as documented', held, detail))

    stuck = stuck_app("key")
    stuck_by_x = stuck_app("close")
    results.append(
        (
            "a stuck application reports the gesture, the timeline, the bridge and the windows",
            all(
                needle in stuck
                for needle in (
                    "the Salir key (S)",
                    "window=visible",
                    "page=alive",
                    "reading: the bridge had already claimed the close",
                    "WindowsFormsParkingWindow",
                )
            )
            and "the title-bar X (WM_CLOSE)" in stuck_by_x,
            stuck.replace("\n", " | "),
        )
    )

    crash = crash_report()
    results.append(
        (
            "a launch that died before the window carries its startup log and traceback",
            all(
                needle in crash
                for needle in (
                    "never exposed a page",
                    "startup-20261204T101500000000Z.log",
                    "frozen: True",
                    "UNHANDLED EXCEPTION",
                    "cannot import name 'clr'",
                )
            ),
            crash.replace("\n", " | "),
        )
    )

    for label, held, detail in results:
        print(f"{'ok  ' if held else 'FAIL'} {label}: {detail}")
    failures = sum(1 for _, held, _ in results if not held)
    print(f"\n{len(results) - failures} of {len(results)} hold")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
