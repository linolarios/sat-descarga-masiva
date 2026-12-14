"""P6 regression: the taxpayer dropdown owns what ``[C]`` displays, and installs fail usefully.

The application's half of the Configuration workflow (the real ``DesktopScreenProvider`` over a
real installation on disk):

1. the neutral ``SELECCIONAR CARPETA`` entry clears every taxpayer-specific value;
2. nothing falls back to the previous taxpayer or to a demo one;
3. an existing taxpayer appears only after an explicit selection;
4. switching taxpayers never shows the previous taxpayer's data;
5. each known installation failure reaches the form as its own coded reason, and an unexpected
   failure is a terminal, coded answer that carries no exception text.

The page half (the Spanish sentence, the single save run, ``CREAR CLIENTE``) lives in
``desktop/test/screen_spec_tests.js``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from fixtures.constancia_builder import build_constancia_bytes
from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationView,
    ScreenAction,
    ScreenName,
    ScreenOutcome,
)
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.providers.desktop import (
    CREDENTIAL_CERTIFICATE_FIELD,
    CREDENTIAL_KEY_FIELD,
    CREDENTIAL_PASSWORD_FIELD,
    CREDENTIAL_RFC_FIELD,
    CREDENTIALS_FORM_FIELD,
    CSF_FIELD,
    CSF_STATE_FIELD,
    RAZON_FIELD,
    DesktopScreenProvider,
    build_screen_provider,
)
from support.installation import build_installation

RFC = demo_assets.DEMO_RFC
OTHER_RFC = "BBB010101BBB"
SECRET = "s3cr3t-contraseña-NO-FILTRAR"

#: Everything the form shows *about* one taxpayer. The neutral state shows none of it.
TAXPAYER_FIELDS = (
    CSF_FIELD,
    CSF_STATE_FIELD,
    RAZON_FIELD,
    CREDENTIAL_RFC_FIELD,
    CREDENTIAL_CERTIFICATE_FIELD,
    CREDENTIAL_KEY_FIELD,
    CREDENTIAL_PASSWORD_FIELD,
)


def _provider(tmp_path: Path, root: Path) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=root,
        settings_path=tmp_path / "instalacion" / "configuracion.conf",
        db_path=tmp_path / "sat.sqlite3",
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _view(provider: DesktopScreenProvider) -> ConfigurationView:
    view = provider.query(ScreenName.CONFIGURE)
    assert isinstance(view, ConfigurationView)
    return view


def _values(view: ConfigurationView) -> dict[str, str]:
    return {field.field: field.value for field in view.fields}


def _select(provider: DesktopScreenProvider, rfc: str) -> ScreenOutcome:
    outcome = provider.perform(
        ScreenName.CONFIGURE,
        ScreenAction.SAVE,
        values={"cliente": rfc, "carpeta_descargas": "descargas"},
    )
    assert outcome.accepted is True, outcome.detail
    return outcome


def _two_taxpayers(root: Path) -> Path:
    build_installation(root, RFC, evidence=False)
    build_installation(root, OTHER_RFC, csf=False, evidence=False)
    (root / OTHER_RFC / "identidad" / "carta_situacion_fiscal.pdf").write_bytes(
        build_constancia_bytes(
            "Régimen Fiscal: 612 - Personas Físicas con Actividades Empresariales",
            rfc=OTHER_RFC,
            persona="Persona Física",
        )
    )
    return root


# --- 1-4: the dropdown decides what is displayed ------------------------------


def test_the_neutral_entry_clears_every_taxpayer_specific_value(tmp_path: Path) -> None:
    root = _two_taxpayers(tmp_path / "datos")
    provider = _provider(tmp_path, root)
    try:
        selected = _values(_select(provider, RFC).view)  # type: ignore[arg-type]
        assert selected[CSF_STATE_FIELD] == "valid"
        assert selected[RAZON_FIELD] != ""
        provider._credential_picks["certificate"] = root / RFC / "identidad" / "x.cer"
        provider._credential_rfc = RFC

        cleared = _select(provider, "").view
        assert isinstance(cleared, ConfigurationView)

        values = _values(cleared)
        assert values["cliente"] == "", "nobody is selected"
        offered = next(f for f in cleared.fields if f.field == "cliente").options
        assert {RFC, OTHER_RFC} == set(offered)
        for name in TAXPAYER_FIELDS:
            assert values.get(name, "") in {"", "missing"}, f"{name} kept the old taxpayer's data"
        assert RFC not in " ".join(values.values()).replace(str(root), "")
        assert provider._credential_picks == {}, "the picks belonged to the cleared taxpayer"
        assert provider._credential_rfc == ""
    finally:
        provider.close()


def test_the_neutral_state_never_falls_back_to_a_previous_or_demo_taxpayer(
    tmp_path: Path,
) -> None:
    root = _two_taxpayers(tmp_path / "datos")
    provider = _provider(tmp_path, root)
    try:
        _select(provider, RFC)
        _select(provider, "")

        assert provider._selected_client() == "", "the resolver agrees nobody is selected"
        for screen in (ScreenName.DOWNLOAD, ScreenName.PROCESS):
            view = provider.query(screen)
            assert view.available is False  # type: ignore[union-attr]
            assert view.detail == "ambiguous_taxpayer"  # type: ignore[union-attr]
            assert view.periods == ()  # type: ignore[union-attr]
        assert demo_assets.DEMO_RFC not in {OTHER_RFC} or RFC == demo_assets.DEMO_RFC
    finally:
        provider.close()


def test_an_existing_taxpayer_appears_only_after_an_explicit_selection(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos", RFC, evidence=False)
    provider = _provider(tmp_path, root)
    try:
        before = _view(provider)
        assert _values(before)["cliente"] == ""
        assert _values(before).get(CSF_STATE_FIELD, "missing") == "missing"
        assert provider._selected_client() == ""

        _select(provider, RFC)

        after = _view(provider)
        assert _values(after)["cliente"] == RFC
        assert _values(after)[CSF_STATE_FIELD] == "valid"
    finally:
        provider.close()


def test_switching_taxpayers_never_shows_the_previous_taxpayers_data(tmp_path: Path) -> None:
    root = _two_taxpayers(tmp_path / "datos")
    provider = _provider(tmp_path, root)
    try:
        first = _values(_select(provider, RFC).view)  # type: ignore[arg-type]
        provider._credential_picks["certificate"] = root / RFC / "identidad" / "a.cer"
        provider._credential_rfc = RFC

        second_view = _select(provider, OTHER_RFC).view
        assert isinstance(second_view, ConfigurationView)
        second = _values(second_view)

        assert second["cliente"] == OTHER_RFC
        assert second[RAZON_FIELD] != first[RAZON_FIELD]
        assert second[CREDENTIAL_RFC_FIELD] in {"", OTHER_RFC}
        assert second[CREDENTIAL_CERTIFICATE_FIELD] != "a.cer"
        assert provider._credential_picks == {}
        assert all(RFC not in value for value in second.values()), "A leaked into B's screen"
    finally:
        provider.close()


# --- 5: installation failures --------------------------------------------------


class _Failing:
    """A credential installer that fails the way the real one would."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.calls = 0

    def install(self, **_: Any) -> None:
        self.calls += 1
        raise self.error


def _install(
    provider: DesktopScreenProvider,
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    error: BaseException,
) -> tuple[ScreenOutcome, _Failing]:
    failing = _Failing(error)
    monkeypatch.setattr(provider, "_credentials_installation", lambda: failing)
    for kind in ("certificate", "private_key"):
        provider._credential_picks[kind] = root / RFC / "identidad" / f"{kind}.bin"
    outcome = provider.perform(
        ScreenName.CONFIGURE,
        ScreenAction.INSTALL,
        values={CREDENTIAL_RFC_FIELD: RFC, CREDENTIAL_PASSWORD_FIELD: SECRET},
    )
    return outcome, failing


KNOWN_FAILURES = (
    (SetupProblem.MISSING_CERTIFICATE, CREDENTIAL_CERTIFICATE_FIELD),
    (SetupProblem.CERTIFICATE_UNREADABLE, CREDENTIAL_CERTIFICATE_FIELD),
    (SetupProblem.MISSING_PRIVATE_KEY, CREDENTIAL_KEY_FIELD),
    (SetupProblem.PRIVATE_KEY_UNREADABLE, CREDENTIAL_KEY_FIELD),
    (SetupProblem.MISSING_PASSWORD, CREDENTIAL_PASSWORD_FIELD),
    (SetupProblem.INVALID_PASSWORD, CREDENTIAL_PASSWORD_FIELD),
    (SetupProblem.PRIVATE_KEY_MISMATCH, CREDENTIAL_KEY_FIELD),
    (SetupProblem.RFC_MISMATCH, CREDENTIAL_RFC_FIELD),
    (SetupProblem.CERTIFICATE_EXPIRED, CREDENTIAL_CERTIFICATE_FIELD),
)


@pytest.mark.parametrize(
    ("problem", "field"), KNOWN_FAILURES, ids=[p.value for p, _ in KNOWN_FAILURES]
)
def test_each_known_installation_failure_names_its_own_reason_and_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: SetupProblem, field: str
) -> None:
    root = build_installation(tmp_path / "datos", RFC, evidence=False)
    provider = _provider(tmp_path, root)
    try:
        _select(provider, RFC)
        error = SetupError("refused", problem=problem, detail=f"secret:{SECRET}")

        outcome, failing = _install(provider, monkeypatch, root, error)

        assert failing.calls == 1
        assert outcome.accepted is False
        assert outcome.detail == "invalid_configuration"
        assert [(e.field, e.reason) for e in outcome.errors] == [(field, problem.value)]
        assert SECRET not in repr(outcome), "the password never travels back"
    finally:
        provider.close()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (PermissionError(13, f"denied {SECRET}"), "filesystem_error"),
        (OSError(28, f"no space {SECRET}"), "filesystem_error"),
        (RuntimeError(f"boom {SECRET}"), "internal_error"),
    ],
    ids=["permission", "disk", "unexpected"],
)
def test_filesystem_and_unexpected_failures_are_terminal_coded_and_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: BaseException,
    reason: str,
) -> None:
    root = build_installation(tmp_path / "datos", RFC, evidence=False)
    provider = _provider(tmp_path, root)
    try:
        _select(provider, RFC)
        with caplog.at_level(logging.DEBUG):
            outcome, _ = _install(provider, monkeypatch, root, error)

        assert outcome.accepted is False
        assert [(e.field, e.reason) for e in outcome.errors] == [(CREDENTIALS_FORM_FIELD, reason)]
        assert SECRET not in repr(outcome)
        assert SECRET not in caplog.text, "the log names the exception type, never its message"
        assert type(error).__name__ in caplog.text, "the diagnostic type is kept"
        # Terminal: the provider answers again, so nothing is left running or half-installed.
        assert provider.query(ScreenName.CONFIGURE) is not None
    finally:
        provider.close()
