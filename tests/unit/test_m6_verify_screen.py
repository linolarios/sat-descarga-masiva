"""M6-DESKTOP-UI step 5: Verificar's seven probes, none of them a secret or a socket.

A readiness screen is only useful if it is *true*: a probe that asks the network reports
someone else's uptime, a probe that reads the FIEL leaks it, and a probe that guesses is
worse than no probe. So the seven checks here are all local, all real, and each one names
the thing it actually verified:

``identity``    — the FIEL's certificate and key are present, theirs and in force (§7's
                  **identity** readiness — never the password, never the key's contents);
``settings``    — the required configuration fields hold something;
``storage``     — a save could land (asked, not performed);
``assets``      — the committed demo inputs are present;
``package``     — the package still hashes to what its manifest claims (§6a.2);
``mapping``     — the chart resolves every role a rule can name;
``fiscal``      — the production parser reads the committed CFDI into the document it names.

The level is not a score: the identity check gates it, because an installation with no FIEL
cannot download whatever else passes. ``identity`` rather than ``credentials`` is deliberate
and pinned below: nothing this screen asks proves a password is available or that SAT would
accept the key, and a row labelled otherwise would promise a login it never performed.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import cast

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
    ScreenAction,
    ScreenName,
    ScreenProvider,
    VerificationLevel,
    VerificationView,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    ScriptedCredentialSource,
    build_screen_provider,
)
from support.installation import build_installation

CHECKS = ["identity", "settings", "storage", "evidence", "mapping", "fiscal"]


class _NoCredentialSource(ScriptedCredentialSource):
    """A source with nothing to sign with: the one failure nothing else can work around.

    Composition still resolves one identity to build the Download use case (that is what an
    executor needs), so only the *readiness* answer differs — which is exactly the fact the
    probe is asking about.
    """

    def can_resolve(self, client: str) -> bool:
        return False


_WORKDIR: list[Path] = []


@pytest.fixture(autouse=True)
def _hermetic_workdir(tmp_path: Path) -> None:
    """Every provider built here writes into this test's ``tmp_path``, never into ``/tmp``."""
    _WORKDIR[:] = [tmp_path / "source"]


def _provider(**kwargs: object) -> DesktopScreenProvider:
    """A launch over a *complete* installation: constancia, evidence and chart on disk."""
    root = build_installation(_WORKDIR[0].parent)
    provider = build_screen_provider(
        workdir=_WORKDIR[0],
        data_root=root,
        selected_client=demo_assets.DEMO_RFC,
        **kwargs,  # type: ignore[arg-type]
    )
    assert isinstance(provider, ScreenProvider)
    assert isinstance(provider, DesktopScreenProvider)
    return provider


class _NoChart:
    """A mapping provider that has no chart for anybody: one failing probe, nothing else."""

    def mapping_for(self, client_rfc: object) -> object:
        raise RuntimeError(f"no chart for {client_rfc}")


def _checks(provider: DesktopScreenProvider) -> dict[str, bool]:
    return {check.check: check.ok for check in provider.query(ScreenName.VERIFY).checks}


# --- the six checks ----------------------------------------------------------


def test_the_six_checks_are_asked_in_order() -> None:
    provider = _provider()

    view = provider.query(ScreenName.VERIFY)

    assert [check.check for check in view.checks] == CHECKS


def test_a_healthy_installation_reads_ready() -> None:
    provider = _provider()

    view = provider.query(ScreenName.VERIFY)

    assert view.level is VerificationLevel.READY
    assert view.detail is None
    assert _checks(provider) == dict.fromkeys(CHECKS, True)


def test_running_the_screen_asks_all_six_again() -> None:
    """`V` is a *run*: the action re-reads the probes rather than replaying a cached view."""
    provider = _provider()

    outcome = provider.perform(ScreenName.VERIFY, ScreenAction.RUN)

    assert outcome.accepted is True
    assert outcome.view is not None
    view = cast(VerificationView, outcome.view)
    assert [check.check for check in view.checks] == CHECKS


# --- a probe that fails is reported as itself --------------------------------


def test_missing_evidence_degrades_the_screen_without_hiding_the_reason(tmp_path: Path) -> None:
    """No evidence is not a broken parser: `fiscal` still proves the parser reads a CFDI."""
    root = build_installation(tmp_path, evidence=False)
    provider = build_screen_provider(
        workdir=tmp_path / "source", data_root=root, selected_client=demo_assets.DEMO_RFC
    )

    view = provider.query(ScreenName.VERIFY)

    assert view.level is VerificationLevel.DEGRADED
    assert view.detail == "one_check_failed"
    failing = {check.check for check in view.checks if not check.ok}
    assert failing == {"evidence"}
    for check in view.checks:
        assert check.detail == (None if check.ok else f"{check.check}_unavailable")


def test_a_taxpayer_with_no_chart_fails_the_mapping_probe(tmp_path: Path) -> None:
    """A chart is a per-taxpayer artifact: missing it is a failing check, not a silent default."""
    root = build_installation(tmp_path)
    (root / "mappings" / f"{demo_assets.DEMO_RFC}.yaml").unlink()
    provider = build_screen_provider(
        workdir=tmp_path / "source", data_root=root, selected_client=demo_assets.DEMO_RFC
    )

    checks = _checks(provider)

    assert checks["mapping"] is False
    assert checks["evidence"] is True
    assert provider.query(ScreenName.VERIFY).level is VerificationLevel.DEGRADED


def test_without_a_credential_the_screen_is_failed_whatever_else_passes() -> None:
    provider = _provider(credentials=_NoCredentialSource())

    view = provider.query(ScreenName.VERIFY)

    assert view.level is VerificationLevel.FAILED
    assert view.detail == "identity_unavailable"
    assert _checks(provider)["identity"] is False


def test_the_ficheck_is_named_identity_and_never_credentials() -> None:
    """The row reports the FIEL's *files*, not a password this screen never asks for.

    Pinned by name because the distinction is the whole point: a surface that called this
    "credentials" would be claiming an authentication it does not perform, and the run — not
    the status light — is where a password is proven (``missing_password``/``invalid_password``).
    """
    provider = _provider()
    try:
        names = [check.check for check in provider.query(ScreenName.VERIFY).checks]
    finally:
        provider.close()

    assert "identity" in names
    assert "credentials" not in names


def test_an_unwritable_store_fails_the_storage_probe(tmp_path: Path) -> None:
    # Selecting a taxpayer writes the settings file, so the store is writable while the
    # launch is built and only then stops being usable: a file now sits where its folder was.
    config = tmp_path / "config"
    provider = _provider(settings_path=config / "desktop.conf")
    shutil.rmtree(config)
    config.write_text("not a directory", encoding="utf-8")

    checks = _checks(provider)

    assert checks["storage"] is False
    assert checks["settings"] is True, "the values are complete; the destination is not usable"


# --- no secret, no host path, no socket -------------------------------------


def test_the_probes_touch_no_network_and_no_key() -> None:
    """The credential source is asked *whether* it could resolve; nothing is resolved."""
    source = ScriptedCredentialSource()
    provider = _provider(credentials=source)
    resolved = source.resolved

    provider.query(ScreenName.VERIFY)

    assert source.resolved == resolved, "asking must not load or build a second identity"


def test_no_check_detail_carries_a_path_or_a_secret(tmp_path: Path) -> None:
    root = build_installation(tmp_path, evidence=False, chart=False)
    provider = build_screen_provider(
        workdir=tmp_path / "source", data_root=root, selected_client=demo_assets.DEMO_RFC
    )

    for check in provider.query(ScreenName.VERIFY).checks:
        detail = (check.detail or "").lower()
        for forbidden in ("/", "\\", "password", "token", ".key", ".cer"):
            assert forbidden not in detail, (check.check, detail)


@pytest.mark.parametrize("level", list(VerificationLevel))
def test_every_level_the_port_defines_is_reachable(level: VerificationLevel) -> None:
    """READY, DEGRADED and FAILED are all answers this screen can give, so none is dead."""
    provider = {
        VerificationLevel.READY: _provider,
        VerificationLevel.DEGRADED: lambda: _provider(mapping=_NoChart()),
        VerificationLevel.FAILED: lambda: _provider(credentials=_NoCredentialSource()),
    }[level]()

    assert provider.query(ScreenName.VERIFY).level is level
