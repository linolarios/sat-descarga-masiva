"""Both quit paths of the smoke test, checked without Windows.

The smoke test hung on the runner after it posted ``WM_CLOSE``, and the reason was the *target*,
not the application: ``close_window`` messaged the first top-level window of the process, and a
WinForms process owns infrastructure windows besides its form, so the message went somewhere that
ignores it — indistinguishable from "the application ignores the X".

This check reproduces that shape on any machine. Win32 is faked (the decoy window is listed first,
exactly like the parking window), CDP is faked, and the four properties that matter are asserted:

1. ``close_window`` messages the form, never the decoy;
2. with no form at all it fails, names the title it wanted, and lists what it found — posting
   nothing;
3. ``quit_via="key"`` dispatches the Salir key and sends no window message;
4. ``quit_via="close"`` sends ``WM_CLOSE`` to the form and does not press Salir.

Run ``python packaging\\windows\\quit_paths_check.py``. Exit code 0 means all four hold.
"""

from __future__ import annotations

import ctypes
import sys
import types
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:  # websocket-client is a CI dependency; the check itself never opens a socket
    import websocket  # noqa: F401
except ImportError:
    sys.modules.setdefault("websocket", types.ModuleType("websocket"))

import smoke_test  # noqa: E402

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
    """A launched application that exits with 0 as soon as it is waited for."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode = 0
        self.killed = False

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def kill(self) -> None:
        self.killed = True


class FakeDevTools:
    """Records every expression the smoke test evaluates."""

    instances: list[FakeDevTools] = []

    def __init__(self, _url: str) -> None:
        self.expressions: list[str] = []
        FakeDevTools.instances.append(self)

    def close(self) -> None:
        pass

    def eval(self, expression: str) -> Any:
        self.expressions.append(expression)
        return None

    def wait_for(self, expression: str, *, timeout: float = 60.0) -> Any:
        self.expressions.append(expression)
        return "ready"


def install_fakes() -> None:
    """Point the smoke test at the fakes, leaving its own logic untouched."""
    ctypes.windll = types.SimpleNamespace(user32=FakeUser32())  # type: ignore[attr-defined]
    smoke_test._target = lambda port: {"webSocketDebuggerUrl": "ws://fake"}  # type: ignore[assignment]
    smoke_test._observe_surface = lambda dt, *, expect_selected: {}  # type: ignore[assignment]
    smoke_test.DevTools = FakeDevTools  # type: ignore[assignment]
    smoke_test._free_port = lambda: 9222  # type: ignore[assignment]
    smoke_test.subprocess.Popen = lambda *a, **k: FakeProcess(FORM_PID)  # type: ignore[assignment]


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


def main() -> int:
    install_fakes()
    results: list[tuple[str, bool, str]] = []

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

    for label, held, detail in results:
        print(f"{'ok  ' if held else 'FAIL'} {label}: {detail}")
    failures = sum(1 for _, held, _ in results if not held)
    print(f"\n{len(results) - failures} of {len(results)} hold")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
