"""M6-DESKTOP-P2: what the page says about the taxpayer and the credential, in a browser.

The unit tests prove the *facts*; these prove that the facts reach the window and that a
person reading it cannot be misled. Everything is driven through the real staged page over
the real loopback transport, and the provider is the real ``RealAppStateProvider``
wherever the claim is about an installation — a stub would only prove the stub.

Four claims, one per test:

- the strip shows the registered name *and* the RFC of the contributor that exists;
- a fresh installation says nobody is selected, and says it as a sentence;
- a certificate that expired is drawn as expired, and SAT authentication is not claimed;
- a state change reaches the header through the page's own refresh path, not a reload.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import html as html_module
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fixtures.desktop_browser import CHROME, launch, probe, run_chrome, url
from fixtures.fiel_certificates import certificate, private_key_bytes
from sat_descarga_masiva.application.ports.desktop import (
    AppCommand,
    AppState,
    ClientSource,
    ClientSummary,
    CommandResult,
    CredentialState,
    CredentialSummary,
    PersistenceScope,
)
from sat_descarga_masiva.composition.providers.app_state import RealAppStateProvider
from sat_descarga_masiva.domain.model.contributor import (
    ContributorProfile,
    ContributorProfileRecord,
    PersonaTipo,
    RegimenFiscal,
    SituacionFiscal,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryContributorProfileRepository,
)

pytestmark = pytest.mark.skipif(CHROME is None, reason="no headless Chrome available")

RFC = "AAA010101AAA"
NOW = dt.datetime(2026, 11, 28, 10, 24, tzinfo=dt.UTC)
TAXPAYER = "ESCUELA KEMPER URGATE"


class _Clock:
    """The instant the test decides on, so an expiry window is a fact and not today."""

    def now(self) -> dt.datetime:
        return NOW


def _installation(root: Path, *, cer: bytes | None = None) -> Path:
    """One client folder in §7's layout, as an installation would have it."""
    identity = root / RFC / "identidad"
    identity.mkdir(parents=True, exist_ok=True)
    if cer is not None:
        (identity / f"{RFC}.cer").write_bytes(cer)
        (identity / f"{RFC}.key").write_bytes(private_key_bytes())
    return root


def _provider(root: Path, *, profiles: InMemoryContributorProfileRepository | None = None) -> Any:
    """The production read model, over ``root`` as its installation."""
    return RealAppStateProvider(
        profiles=profiles if profiles is not None else InMemoryContributorProfileRepository(),
        clock=_Clock(),
        data_root=root,
        selected=lambda: RFC,
    )


def _onboarded() -> ContributorProfileRecord:
    return ContributorProfileRecord(
        profile=ContributorProfile(
            rfc=Rfc(RFC),
            nombre=TAXPAYER,
            persona_tipo=PersonaTipo.MORAL,
            regimen_fiscal=RegimenFiscal(code="601", description="General"),
            situacion_fiscal=SituacionFiscal.ACTIVO,
        ),
        csf_hash="a" * 64,
        csf_obtained_at=NOW,
        profile_version=1,
        recorded_at=NOW,
    )


@contextlib.contextmanager
def serving(provider: Any, root: Path) -> Iterator[Any]:
    handle = launch(provider, root)
    try:
        yield handle
    finally:
        handle.close()


def _observe(handle: Any, name: str, body: str) -> dict[str, str]:
    """Drive a probe page and return the ``data-probe-*`` attributes it published."""
    staged = handle.staged_dir
    assert staged is not None and staged.is_dir()
    page = probe(staged, name, body)
    dom = run_chrome(url(handle, page), mode="dom")
    return {
        key: html_module.unescape(value)
        for key, value in re.findall(r'data-probe-([a-z_]+)="([^"]*)"', dom)
    }


#: Read the three fields a person actually looks at, plus the facts behind them.
_HEADER = """
  api.mark("label", api.label());
  api.mark("client", api.text(".client-value"));
  api.mark("fiel", api.text("#fiel-value"));
  api.mark("check", api.text("#fiel-check"));
  api.mark("credential", document.documentElement.getAttribute("data-sat-credential"));
  api.mark("taxpayer", document.documentElement.getAttribute("data-sat-taxpayer"));
  api.mark("persistence", document.documentElement.getAttribute("data-sat-persistence"));
"""


def test_the_header_shows_the_real_name_and_rfc(tmp_path: Path) -> None:
    """The taxpayer the installation holds, with both identifiers a person needs."""
    profiles = InMemoryContributorProfileRepository()
    profiles.save(_onboarded())
    root = _installation(tmp_path / "instalacion", cer=certificate())
    body = (
        _HEADER
        + """
  api.mark("tooltip", document.querySelector(".client-value").getAttribute("title"));
"""
    )

    with serving(_provider(root, profiles=profiles), tmp_path / "launch") as handle:
        seen = _observe(handle, "header", body)

    assert seen["client"] == f"{TAXPAYER} \u00b7 {RFC}"
    assert seen["tooltip"] == f"{TAXPAYER} \u2014 RFC {RFC}"
    assert seen["fiel"] == "VIGENTE"
    # A certificate in force is not a session, and the strip must not pretend otherwise.
    assert seen["check"] == ""
    assert seen["label"] == "SIN VALIDAR AUTENTICACI\u00d3N SAT"
    assert seen["credential"] == "configured"
    assert seen["taxpayer"] == "selected"
    assert seen["persistence"] == "session"


def test_a_fresh_installation_names_nobody(tmp_path: Path) -> None:
    """Nothing configured: no fabricated taxpayer, and a sentence that says what to do."""
    # `innerText`, not `textContent`: scripts are not drawn, and the probe's own source
    # would otherwise count as something the window shows.
    body = (
        _HEADER
        + """
  api.mark("visible", document.body.innerText.replace(/\\s+/g, " ").trim());
"""
    )

    instalacion = tmp_path / "instalacion"
    instalacion.mkdir()  # configured but empty: nobody selected, not a missing folder
    with serving(_provider(instalacion), tmp_path / "launch") as handle:
        seen = _observe(handle, "empty", body)

    assert seen["client"] == "SIN CONTRIBUYENTE"
    assert seen["label"] == "SIN CONTRIBUYENTE SELECCIONADO"
    assert seen["fiel"] == "NO CONFIGURADA"
    assert seen["credential"] == "not_configured"
    assert seen["taxpayer"] == "none"
    # Nothing the demo provider carries may be visible on a production surface.
    for fabricated in ("ACME", "LISTA", "SISTEMA LISTO"):
        assert fabricated not in seen["visible"], f"a fresh installation still showed {fabricated}"


def test_an_expired_certificate_is_drawn_as_expired(tmp_path: Path) -> None:
    """The one status a header must never round up to "ready"."""
    expired = certificate(
        not_before=NOW - dt.timedelta(days=400), not_after=NOW - dt.timedelta(days=1)
    )
    profiles = InMemoryContributorProfileRepository()
    profiles.save(_onboarded())
    root = _installation(tmp_path / "instalacion", cer=expired)
    body = _HEADER + 'api.mark("styled", document.querySelector("#fiel-value").className);'

    with serving(_provider(root, profiles=profiles), tmp_path / "launch") as handle:
        seen = _observe(handle, "expired", body)

    assert seen["fiel"] == "VENCIDO"
    assert seen["check"] == ""
    assert seen["label"] == "CERTIFICADO VENCIDO"
    assert seen["credential"] == "certificate_expired"
    assert "is-not-ready" in seen["styled"]


class _ChangingProvider:
    """A provider whose answer changes between reads: what a configuration change looks like."""

    def __init__(self, before: AppState, after: AppState) -> None:
        self._state = before
        self._after = after
        self.reads = 0

    def app_state(self) -> AppState:
        self.reads += 1
        return self._state

    def execute(self, command: AppCommand) -> CommandResult:
        self._state = self._after
        return CommandResult(accepted=True)


def test_a_state_change_reaches_the_header_without_a_reload(tmp_path: Path) -> None:
    """The refresh path: the same one read boot uses, driven by the page's own event."""
    before = AppState(
        ready=True,
        detail="no_taxpayer",
        client=None,
        credentials=CredentialSummary(state=CredentialState.NOT_CONFIGURED),
        available_commands=tuple(AppCommand),
        persistence=PersistenceScope.SESSION,
    )
    after = AppState(
        ready=True,
        detail=None,
        client=ClientSummary(name=TAXPAYER, rfc=RFC, source=ClientSource.PROFILE),
        credentials=CredentialSummary(state=CredentialState.CONFIGURED),
        available_commands=tuple(AppCommand),
        persistence=PersistenceScope.SESSION,
    )
    provider = _ChangingProvider(before, after)
    body = """
  api.mark("before", api.text(".client-value"));
  api.click("P");
  setTimeout(function () {
    api.mark("after_click", api.text(".client-value"));
    document.dispatchEvent(new CustomEvent("sat:state-changed"));
    setTimeout(function () {
      api.mark("after_event", api.text(".client-value"));
      api.mark("label_after_event", api.label());
      api.mark("fiel_after_event", api.text("#fiel-value"));
    }, 120);
  }, 120);
"""

    with serving(provider, tmp_path / "launch") as handle:
        seen = _observe(handle, "refresh", body)

    assert seen["before"] == "SIN CONTRIBUYENTE"
    # A menu activation asks the application for a command, not for the state: the header
    # moves when something *says* the state moved, which is the event the screens emit.
    assert seen["after_click"] == "SIN CONTRIBUYENTE"
    assert seen["after_event"] == f"{TAXPAYER} \u00b7 {RFC}"
    assert seen["label_after_event"] == "SIN VALIDAR AUTENTICACI\u00d3N SAT"
    assert seen["fiel_after_event"] == "VIGENTE"
    assert provider.reads >= 2


def test_no_credential_material_reaches_the_page(tmp_path: Path) -> None:
    """A surface cannot leak what it was never given (§6/§7)."""
    root = _installation(tmp_path / "instalacion", cer=certificate())
    profiles = InMemoryContributorProfileRepository()
    profiles.save(_onboarded())

    with serving(_provider(root, profiles=profiles), tmp_path / "launch") as handle:
        staged = handle.staged_dir
        assert staged is not None
        page = probe(staged, "secrets", _HEADER)
        dom = run_chrome(url(handle, page), mode="dom")

    for secret in ("password", "PRIVATE KEY", ".cer", ".key", "base64", "vault"):
        assert secret not in dom, f"the page received {secret}"
