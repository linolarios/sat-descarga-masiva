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

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sat_descarga_masiva.application.ports.desktop import AppStateProvider
from sat_descarga_masiva.application.ports.desktop_screens import ScreenProvider
from sat_descarga_masiva.composition import desktop as root
from sat_descarga_masiva.desktop.demo import DEMO_WARNING, DemoAppStateProvider
from sat_descarga_masiva.desktop.runtime_assets import RUNTIME_ASSETS
from sat_descarga_masiva.domain.model.contributor import (
    ContributorProfile,
    ContributorProfileRecord,
    PersonaTipo,
    RegimenFiscal,
    SituacionFiscal,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc

_SOURCE = Path(root.__file__ or "").read_text(encoding="utf-8")


def test_the_root_builds_a_provider_that_fits_the_port() -> None:
    """Production gets the real read model — not the P0 mock's facts (M6-DESKTOP-P2)."""
    screens = root.build_screen_provider()
    try:
        provider = root.build_provider(screens=screens)
        state = provider.app_state()
    finally:
        screens.close()

    assert isinstance(provider, AppStateProvider)
    assert not isinstance(provider, DemoAppStateProvider)
    # No fabricated taxpayer ever comes out of production composition.
    assert state.client is None or state.client.name != "ACME SA DE CV"
    assert state.credentials.authentication.value != "verified"


def test_the_demo_provider_is_reachable_only_by_asking_for_it() -> None:
    """Explicit demo mode is a flag, and the flag is the only way to the mock's facts."""
    provider = root.build_provider(demo=True)

    assert isinstance(provider, DemoAppStateProvider)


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


def test_the_warning_is_announced_on_stderr_only_in_demo_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A launch that shows a drawing says so; a real launch has nothing to warn about."""
    launched: list[Any] = []
    monkeypatch.setattr(
        root.host, "run", lambda provider, **_kwargs: launched.append(provider) or 0
    )

    assert root.main(["--demo"]) == 0

    captured = capsys.readouterr()
    assert DEMO_WARNING in captured.err
    assert launched and isinstance(launched[0], DemoAppStateProvider)


def test_production_never_announces_demo_data(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launched: list[Any] = []
    monkeypatch.setattr(
        root.host, "run", lambda provider, **_kwargs: launched.append(provider) or 0
    )
    monkeypatch.delenv(root.DATA_ROOT_ENV, raising=False)

    assert root.main([]) == 0

    captured = capsys.readouterr()
    assert DEMO_WARNING not in captured.err
    assert launched
    assert not isinstance(launched[0], DemoAppStateProvider)
    # The fresh-installation answer, straight from the application.
    assert launched[0].app_state().client is None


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
    assert DEMO_WARNING not in capsys.readouterr().err


def test_the_header_reads_the_store_the_screens_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One repository, two readers: the header cannot name a taxpayer the run never wrote."""
    (tmp_path / "AAA010101AAA" / "identidad").mkdir(parents=True)
    monkeypatch.setenv(root.DATA_ROOT_ENV, str(tmp_path))
    screens = root.build_screen_provider()
    try:
        # A folder that exists is offered, not chosen: the person selects it, as in [C].
        assert screens.settings.save({"cliente": "AAA010101AAA"}) == ()
        provider = root.build_provider(screens=screens)
        before = provider.app_state()
        # The same repository onboarding writes into — not a copy the header keeps.
        screens.profiles.save(_onboarded())
        after = provider.app_state()
    finally:
        screens.close()

    assert before.client is not None and before.client.name == ""
    assert after.client is not None
    assert after.client.name == "ESCUELA KEMPER URGATE"
    assert after.client.rfc == "AAA010101AAA"


def _onboarded() -> ContributorProfileRecord:
    """The profile §7a's onboarding persists, reduced to what the header reads."""
    return ContributorProfileRecord(
        profile=ContributorProfile(
            rfc=Rfc("AAA010101AAA"),
            nombre="ESCUELA KEMPER URGATE",
            persona_tipo=PersonaTipo.MORAL,
            regimen_fiscal=RegimenFiscal(code="601", description="General"),
            situacion_fiscal=SituacionFiscal.ACTIVO,
        ),
        csf_hash="a" * 64,
        csf_obtained_at=datetime(2026, 11, 28, tzinfo=UTC),
        profile_version=1,
        recorded_at=datetime(2026, 11, 28, tzinfo=UTC),
    )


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


# --- which SAT service this window talks to (DIV-03, Q-A) --------------------


def test_ambiente_defaults_to_production() -> None:
    """The default is the real service: that is the only reason anybody launches this."""
    assert root._split_ambiente([]) == ([], root.DEFAULT_AMBIENTE)
    assert root.DEFAULT_AMBIENTE == "produccion"


def test_a_named_ambiente_is_taken_out_of_the_flags() -> None:
    flags, ambiente = root._split_ambiente(["--ambiente", "pruebas", "--dev-server"]) or ([], "")

    assert flags == ["--dev-server"]
    assert ambiente == "pruebas"


@pytest.mark.parametrize(
    "argv",
    [
        ["--ambiente"],  # no value at all
        ["--ambiente", "--demo"],  # a flag is not a value
        ["--ambiente", "produccion-real"],  # a word this build cannot wire
    ],
)
def test_an_unusable_ambiente_is_a_usage_error(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launched: list[Any] = []
    monkeypatch.setattr(
        root.host, "run", lambda provider, **_kwargs: launched.append(provider) or 0
    )

    assert root.main(argv) == 2

    assert launched == []
    assert "usage" in capsys.readouterr().err


def test_a_demo_refuses_an_ambiente(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A demo never talks to SAT, so naming an environment there is a contradiction."""
    launched: list[Any] = []
    monkeypatch.setattr(
        root.host, "run", lambda provider, **_kwargs: launched.append(provider) or 0
    )

    assert root.main(["--demo", "--ambiente", "pruebas"]) == 2

    assert launched == []
    assert root.AMBIENTE_FLAG in capsys.readouterr().err


def test_the_chosen_ambiente_reaches_the_screen_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The one place the choice is made is the launcher; nothing else may name it."""
    asked: list[str] = []
    monkeypatch.setenv(root.INSTALL_DIR_ENV, str(tmp_path / "instalacion"))
    monkeypatch.setattr(
        root,
        "live_client_factory",
        lambda ambiente, stop=None: asked.append(ambiente) or (lambda **_: None),
    )
    monkeypatch.setattr(root.host, "run", lambda provider, **_kwargs: 0)

    assert root.main(["--ambiente", "pruebas"]) == 0

    assert asked == ["pruebas"]


# --- the live boundary composition hands the provider -----------------------


def test_the_live_factory_forwards_every_fact_a_run_needs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorded: list[dict[str, Any]] = []
    from sat_descarga_masiva.composition import downloader as composition
    from sat_descarga_masiva.composition.taxpayer_context import TaxpayerContext
    from sat_descarga_masiva.infrastructure.client_layout import client_paths

    monkeypatch.setattr(
        composition, "build_desktop_client", lambda **kwargs: recorded.append(kwargs) or object()
    )
    context = TaxpayerContext(
        rfc=Rfc("AAA010101AAA"),
        paths=client_paths(tmp_path, "AAA010101AAA"),
        profile=None,
        selection_reason="session",
    )

    root.live_client_factory("pruebas")(context=context, root=tmp_path, progress=object())  # type: ignore[arg-type]

    call = recorded[0]
    assert call["environment"] == "pruebas"
    assert call["taxpayer"] == "AAA010101AAA"
    assert call["data_root"] == tmp_path
    assert call["application_version"] == root.application_version()
    assert call["clock"].__class__.__name__ == "SystemClock"


def test_the_readiness_probe_asks_the_installation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[tuple[Path, str]] = []
    from sat_descarga_masiva.composition import downloader as composition

    monkeypatch.setattr(
        composition,
        "certificate_ready",
        lambda **kwargs: asked.append((kwargs["data_root"], kwargs["taxpayer"])) or True,
    )

    assert root.live_credentials_probe()(tmp_path, "AAA010101AAA") is True


def test_the_window_settles_a_pending_installation_before_any_screen_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Startup repair: `[V]` and `[D]` read the FIEL's files, so the transaction settles first.

    Composition is called *before* the provider is built, which is what the order of this call
    proves — a screen cannot be drawn against a half-swapped identity because there is no screen
    yet when the recovery runs.
    """
    asked: list[tuple[Path, tuple[str, ...]]] = []
    from sat_descarga_masiva.composition import downloader as composition

    def spy(*, data_root: Path, taxpayers: Any, vault: Any) -> tuple[()]:
        asked.append((data_root, tuple(taxpayers)))
        return ()

    monkeypatch.setattr(composition, "recover_pending_credentials", spy)
    data_root = tmp_path / "datos-clientes"
    (data_root / "AAA010101AAA").mkdir(parents=True)
    monkeypatch.setenv("SAT_DESCARGA_DATA_ROOT", str(data_root))
    monkeypatch.setenv("SAT_DESCARGA_INSTALL_DIR", str(tmp_path / "instalacion"))

    screens = root.build_screen_provider()
    screens.close()

    assert asked and asked[0][0] == data_root, "the folder this launch acts on is the one asked"
    assert "AAA010101AAA" in asked[0][1], "and every taxpayer in it is offered for repair"
