"""Batch 2: the configuration screen installs a FIEL without ever carrying the password back.

The screen is the *only* surface a person uses to put a `.cer`/`.key`/password on this
machine, so the promises are about what crosses the wire and what does not:

- the section is drawn from the provider's own vocabulary (a group, a field, a pick action),
  not from names the page invents;
- the picker's answer arrives as a **file name** — the host path stays with the application,
  the same rule the data folder already follows (B5);
- the password is written into a masked input the page owns and travels to the provider, and
  never comes back: no view, no outcome and no error carries it;
- a refusal is a reason code on the field that failed, so the form can point at it.

Nothing here mocks the installer or the store: the real use case, the real filesystem store
and a real generated pair run behind the screen, and the only doubles are the two things a
test cannot have — a native file dialog and the OS keyring.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from sat_descarga_masiva.application.ports.desktop_dialogs import (
    FileChoice,
    FilePick,
)
from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationView,
    ScreenAction,
    ScreenName,
    ScreenOutcome,
)
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.credentials.vault import (
    SERVICE_NAME,
    InMemoryCredentialVault,
)
from support.fiel import PASSWORD, TODAY, certificate_bytes, write_pair

RFC = "AAA010101AAA"
CER_FIELD = "credencial_cer"
KEY_FIELD = "credencial_llave"
PASSWORD_FIELD = "credencial_password"
RFC_FIELD = "credencial_rfc"


class _Files:
    """A file dialog that answers what the test says, and remembers what it was asked."""

    def __init__(self, *answers: FilePick) -> None:
        self._answers = list(answers)
        self.asked: list[str] = []

    def choose_file(self, *, purpose: str, extensions: tuple[str, ...] = ()) -> FilePick:
        self.asked.append(purpose)
        return self._answers.pop(0) if self._answers else FilePick(state=FileChoice.CANCELLED)


def _picked(path: Path) -> FilePick:
    return FilePick(state=FileChoice.CHOSEN, path=str(path))


def _provider(
    tmp_path: Path, *, files: _Files | None = None, vault: object | None = None
) -> DesktopScreenProvider:
    root = tmp_path / "datos"
    root.mkdir(parents=True, exist_ok=True)
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        settings_path=tmp_path / "configuracion" / "configuracion.conf",
        data_root=root,
        file_dialog=files,  # type: ignore[arg-type]
        vault=vault or InMemoryCredentialVault(),  # type: ignore[arg-type]
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _fields(outcome: ScreenOutcome) -> dict[str, object]:
    assert isinstance(outcome.view, ConfigurationView)
    return {field.field: field for field in outcome.view.fields}


def _pick(provider: DesktopScreenProvider, kind: str) -> ScreenOutcome:
    return provider.perform(ScreenName.CONFIGURE, ScreenAction.PICK, values={"file": kind})


def _install(
    provider: DesktopScreenProvider,
    *,
    password: str = PASSWORD,
    rfc: str = RFC,
    confirm: bool = False,
) -> ScreenOutcome:
    values = {RFC_FIELD: rfc, PASSWORD_FIELD: password}
    if confirm:
        values["confirm"] = "1"
    return provider.perform(ScreenName.CONFIGURE, ScreenAction.INSTALL, values=values)


def _paired(tmp_path: Path, provider: DesktopScreenProvider, **kwargs: object) -> tuple[Path, Path]:
    """Pick a generated pair the way a person would: two dialog answers, then install."""
    folder = tmp_path / "escritorio"
    cer, key = write_pair(folder, rfc=RFC, **kwargs)  # type: ignore[arg-type]
    files = provider._file_dialog  # noqa: SLF001 - the double this test injected
    files._answers[:] = [_picked(cer), _picked(key)]  # noqa: SLF001
    _pick(provider, "certificate")
    _pick(provider, "private_key")
    return cer, key


def _reasons(outcome: ScreenOutcome) -> dict[str, str]:
    return {error.field: error.reason for error in outcome.errors}


# --- what the section offers -------------------------------------------------


def test_the_configuration_screen_offers_a_credentials_section(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)
        fields = {field.field: field for field in view.fields}
    finally:
        provider.close()

    assert {RFC_FIELD, CER_FIELD, KEY_FIELD, PASSWORD_FIELD} <= set(fields)
    assert fields[RFC_FIELD].group == "credenciales"
    assert fields[RFC_FIELD].read_only is False
    assert fields[CER_FIELD].read_only is True and fields[CER_FIELD].action == "certificate"
    assert fields[KEY_FIELD].read_only is True and fields[KEY_FIELD].action == "private_key"
    assert fields[PASSWORD_FIELD].secret is True
    assert fields[PASSWORD_FIELD].value == "", "a password is never read back to the page"


def test_the_picker_shows_the_file_name_and_never_the_path(tmp_path: Path) -> None:
    """B5: the page may say *which* file, never *where* on this machine."""
    cer, _ = write_pair(tmp_path / "escritorio", rfc=RFC)
    provider = _provider(tmp_path, files=_Files(_picked(cer)))
    try:
        outcome = _pick(provider, "certificate")
        assert outcome.accepted is True
        assert _fields(outcome)[CER_FIELD].value == cer.name
        for other in _fields(outcome).values():
            assert str(tmp_path) not in str(other.value)
    finally:
        provider.close()


def test_a_window_with_no_file_dialog_says_so(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        outcome = _pick(provider, "certificate")
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (False, "file_unavailable")


def test_a_cancelled_pick_changes_nothing(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files())
    try:
        outcome = _pick(provider, "private_key")
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (False, "file_cancelled")
    assert _fields(outcome)[KEY_FIELD].value == ""


def test_an_unknown_file_kind_is_refused(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files(_picked(tmp_path / "x.cer")))
    try:
        _pick(provider, "constancia")
    finally:
        provider.close()


# --- installing from the screen ---------------------------------------------


def test_installing_needs_a_data_folder_first(tmp_path: Path) -> None:
    provider = build_screen_provider(workdir=tmp_path / "source")
    try:
        outcome = _install(provider)
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (False, "no_root_chosen")


def test_installing_needs_both_files(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files())
    try:
        outcome = _install(provider)
    finally:
        provider.close()

    assert outcome.accepted is False
    assert _reasons(outcome) == {CER_FIELD: "required", KEY_FIELD: "required"}


def test_a_valid_pair_is_installed_and_the_client_becomes_selectable(tmp_path: Path) -> None:
    vault = InMemoryCredentialVault()
    provider = _provider(tmp_path, files=_Files(), vault=vault)
    try:
        _paired(tmp_path, provider)
        outcome = _install(provider)
        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)
        offered = {field.field: field for field in view.fields}
    finally:
        provider.close()

    assert outcome.accepted is True, outcome.errors
    assert outcome.detail == "credentials_installed"
    assert (tmp_path / "datos" / RFC / "identidad" / f"{RFC}.cer").is_file()
    assert vault.get(Rfc(RFC)) == PASSWORD
    assert RFC in offered["cliente"].options, "the new folder is a taxpayer the form offers"


def test_a_wrong_password_points_at_the_password_field(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files())
    try:
        _paired(tmp_path, provider)
        outcome = _install(provider, password="equivocada")
    finally:
        provider.close()

    assert outcome.accepted is False
    assert outcome.detail == "invalid_configuration"
    assert _reasons(outcome) == {PASSWORD_FIELD: "invalid_password"}


def test_a_foreign_certificate_points_at_the_rfc_field(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files())
    try:
        _paired(tmp_path, provider)
        outcome = _install(provider, rfc="BBB020202BBB")
    finally:
        provider.close()

    assert _reasons(outcome) == {RFC_FIELD: "rfc_mismatch"}


def test_a_different_pair_asks_before_replacing_then_does_it(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files())
    identity = tmp_path / "datos" / RFC / "identidad"
    try:
        _paired(tmp_path, provider)
        assert _install(provider).accepted is True
        renewed = certificate_bytes(rfc=RFC, not_after=TODAY + timedelta(days=700))
        _paired(tmp_path, provider, certificate=renewed)
        asked = _install(provider)
        before = (identity / f"{RFC}.cer").read_bytes()
        confirmed = _install(provider, confirm=True)
        after = (identity / f"{RFC}.cer").read_bytes()
    finally:
        provider.close()

    assert (asked.accepted, asked.detail) == (False, "credentials_confirm_replace")
    assert before != renewed, "the pair on disk is still the first one"
    assert (confirmed.accepted, confirmed.detail) == (True, "credentials_replaced")
    assert after == renewed


def test_the_password_never_comes_back_in_the_view(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files())
    try:
        _paired(tmp_path, provider)
        outcome = _install(provider)
    finally:
        provider.close()

    assert PASSWORD not in repr(outcome)
    assert PASSWORD not in repr(outcome.view)
    assert _fields(outcome)[PASSWORD_FIELD].value == ""


class _RefusingVault:
    """The OS store says no: the screen must say so too, and install nothing."""

    def get(self, client_rfc: Rfc) -> str | None:
        return None

    def save(self, client_rfc: Rfc, password: str) -> None:
        raise SetupError(
            "no se pudo guardar la contraseña en el llavero del sistema",
            problem=SetupProblem.VAULT_UNAVAILABLE,
            detail=f"llavero: {SERVICE_NAME}",
        )

    def __repr__(self) -> str:
        return "_RefusingVault()"


def test_an_unavailable_secure_store_is_reported_as_such(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files(), vault=_RefusingVault())
    try:
        _paired(tmp_path, provider)
        outcome = _install(provider)
    finally:
        provider.close()

    assert outcome.accepted is False
    assert outcome.detail == "invalid_configuration"
    assert _reasons(outcome) == {"credenciales": "vault_unavailable"}
    identity = tmp_path / "datos" / RFC / "identidad"
    assert not list(identity.glob("*.cer")) and not list(identity.glob("*.key")), (
        "the pair is rolled back: no certificate, no key, and no password anywhere else"
    )


# --- one screen, two groups --------------------------------------------------


def test_saving_the_form_never_treats_a_credential_value_as_configuration(tmp_path: Path) -> None:
    """The groups share one screen and one submit; only ``configuracion`` is stored."""
    provider = _provider(tmp_path, files=_Files())
    try:
        outcome = provider.perform(
            ScreenName.CONFIGURE,
            ScreenAction.SAVE,
            values={"carpeta_descargas": "descargas", RFC_FIELD: RFC, PASSWORD_FIELD: PASSWORD},
        )
        stored = (tmp_path / "configuracion" / "configuracion.conf").read_text(encoding="utf-8")
        installed = (tmp_path / "datos" / RFC).exists()
    finally:
        provider.close()

    assert outcome.accepted is True, outcome.errors
    assert "carpeta_descargas=descargas" in stored
    assert PASSWORD not in stored
    assert installed is False, "a save installs nothing"


def test_a_credential_field_is_not_an_unknown_field_to_the_store(tmp_path: Path) -> None:
    """``unknown_field`` would mean the screen and the store disagree about the form."""
    provider = _provider(tmp_path, files=_Files())
    try:
        outcome = provider.perform(
            ScreenName.CONFIGURE,
            ScreenAction.SAVE,
            values={"carpeta_descargas": "descargas", RFC_FIELD: RFC},
        )
    finally:
        provider.close()

    assert _reasons(outcome) != {RFC_FIELD: "unknown_field"}
    assert isinstance(outcome.errors, tuple)
