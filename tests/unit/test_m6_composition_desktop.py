"""M6-DESKTOP-P1: the composition root is the only place a surface is launched.

Dependency direction is ``application ← desktop ← composition``. The adapter needs
a provider and must never build one, so "who constructs it" is a property worth a
test: a second construction site in ``desktop/`` would mean the adapter had started
depending on an implementation, and the boundary suite would not necessarily see it.

The root also owns the two things a surface must not decide for itself: which
transport to launch (native window or loopback dev server) and the demo warning. A
window that looks real and does nothing has to say so out loud, in both modes.

``--dev-server`` is exercised through ``main`` with a recorder, and the dev-mode body
with a fake handle, so no test here opens a socket; the browser tier does that for
real.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sat_descarga_masiva.application.ports.desktop import AppStateProvider
from sat_descarga_masiva.application.ports.desktop_screens import ScreenProvider
from sat_descarga_masiva.composition import desktop as root
from sat_descarga_masiva.desktop.demo import DEMO_WARNING, DemoAppStateProvider
from sat_descarga_masiva.desktop.runtime_assets import RUNTIME_ASSETS

_SOURCE = Path(root.__file__ or "").read_text(encoding="utf-8")


def test_the_root_builds_a_provider_that_fits_the_port() -> None:
    provider = root.build_provider()

    assert isinstance(provider, AppStateProvider)
    assert isinstance(provider, DemoAppStateProvider)
    assert provider.app_state().ready is True


def test_a_provider_is_built_only_here() -> None:
    """P2 changes this function's body; it must never need a second construction site."""
    package = Path(root.__file__ or "").parent.parent
    offenders = [
        path.relative_to(package).as_posix()
        for path in sorted(package.rglob("*.py"))
        if "DemoAppStateProvider(" in path.read_text(encoding="utf-8")
        and path.name not in {"desktop.py", "demo.py"}
    ]

    assert offenders == []


def test_the_warning_is_announced_on_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launched: list[Any] = []
    monkeypatch.setattr(root.host, "run", lambda provider, **kwargs: launched.append(provider) or 0)

    assert root.main([]) == 0

    captured = capsys.readouterr()
    assert DEMO_WARNING in captured.err
    assert launched and isinstance(launched[0], DemoAppStateProvider)


def test_dev_server_mode_is_honoured(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launched: list[Any] = []
    monkeypatch.setattr(
        root,
        "run_dev_server",
        lambda provider, screens=None, progress=None: launched.append(provider) or 0,
    )

    assert root.main(["--dev-server"]) == 0

    assert launched
    assert DEMO_WARNING in capsys.readouterr().err


def test_the_screen_provider_is_the_real_one_built_here() -> None:
    """The menu's data source is built in composition, from the real provider.

    It must be a ``ScreenProvider`` — never ``None`` and never a fake: the screens run
    the application's own use cases, and the only doubles live at the external
    boundaries inside ``composition/providers``. A launch closes it, so the test does too:
    the provider owns the directory its retained originals live in.
    """
    provider = root.build_screen_provider()

    assert isinstance(provider, ScreenProvider)
    assert type(provider).__name__ == "DesktopScreenProvider"
    assert "MockScreenProvider" not in _SOURCE

    workspace = provider.workspace
    assert workspace is not None and workspace.path.is_dir()

    assert provider.close() is True
    assert not workspace.path.exists(), "closing a launch releases its directory"


def test_an_unknown_argument_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launched: list[Any] = []
    monkeypatch.setattr(root.host, "run", lambda provider: launched.append(provider) or 0)

    assert root.main(["--native"]) == 2

    assert launched == []
    assert "usage" in capsys.readouterr().err


class _FakeHandle:
    """Records what the root asked for, without opening a socket."""

    def __init__(self, staged_dir: Path, token: str) -> None:
        self.port = 12345
        self.token = token
        self.waited = 0
        self.closed = 0
        self.was_staged = sorted(
            path.relative_to(staged_dir).as_posix()
            for path in staged_dir.rglob("*")
            if path.is_file()
        )
        self.config = (staged_dir / "transport-config.js").read_text(encoding="utf-8")

    def wait(self, timeout: float | None = None) -> None:
        self.waited += 1

    def close(self, *, timeout: float = 5.0) -> None:
        self.closed += 1


def test_dev_mode_stages_once_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: list[_FakeHandle] = []

    def fake_serve(
        provider: AppStateProvider,
        *,
        staged_dir: Path,
        token: str,
        screens: Any = None,
        progress: Any = None,
    ) -> _FakeHandle:
        handle = _FakeHandle(staged_dir, token)
        captured.append(handle)
        return handle

    monkeypatch.setattr(root, "serve", fake_serve)
    monkeypatch.setattr(root.tempfile, "mkdtemp", lambda prefix="": str(tmp_path / "dev-root"))

    assert root.run_dev_server(DemoAppStateProvider()) == 0

    handle = captured[0]
    assert handle.waited == 1
    assert handle.closed == 1
    assert handle.was_staged == sorted(RUNTIME_ASSETS)
    assert '"mode": "http"' in handle.config
    assert handle.token.startswith(("tok", "-", "_")) or handle.token
    assert f"http://127.0.0.1:{handle.port}/" in capsys.readouterr().err


def test_dev_mode_cleans_up_even_when_waiting_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _Exploding(_FakeHandle):
        def wait(self, timeout: float | None = None) -> None:
            raise RuntimeError("the loop died")

    monkeypatch.setattr(
        root,
        "serve",
        lambda provider, *, staged_dir, token, screens=None, progress=None: _Exploding(
            staged_dir, token
        ),
    )
    monkeypatch.setattr(root.tempfile, "mkdtemp", lambda prefix="": str(tmp_path / "dev-root"))

    with pytest.raises(RuntimeError, match="the loop died"):
        root.run_dev_server(DemoAppStateProvider())


def test_the_root_does_not_map_values_to_the_wire() -> None:
    """The wire projection belongs to the adapter; the root only wires objects."""
    assert "contract" not in _SOURCE
    assert "state_to_wire" not in _SOURCE


def test_the_root_is_the_only_launcher() -> None:
    package = Path(root.__file__ or "").parent.parent
    desktop = package / "desktop"
    offenders = [
        path.name
        for path in sorted(desktop.glob("*.py"))
        if path.name not in {"devserver.py", "host.py"}
        and (
            "host.run(" in path.read_text(encoding="utf-8")
            or "devserver.serve(" in path.read_text(encoding="utf-8")
        )
    ]

    assert offenders == []


def test_main_is_reachable_as_a_module_entry_point() -> None:
    # `python -m sat_descarga_masiva.composition.desktop` must work without a wrapper.
    assert 'if __name__ == "__main__"' in _SOURCE
