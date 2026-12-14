"""P0: the files already in ``identidad/`` are recognised — constancia and password.

Two shipped defects, both "the application did not read what the accountant already had":

1. ``csf_path()`` returned one hardcoded filename, so a constancia named
   ``carta_situacion_fiscal.pdf`` — the name the SAT portal gives it — was reported missing.
2. ``ClientFielResolver._password`` asked only the OS keyring, so an installation holding
   ``identidad/<RFC>.clave.txt`` (the convention ``cli.descargar`` already documents) was
   asked to type a password that was on disk.

Neither may be "fixed" by inventing a name; these tests pin the documented ones.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import ScreenAction, ScreenName
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.composition.providers.desktop import (
    CSF_STATE_FIELD,
    RAZON_FIELD,
    DesktopScreenProvider,
    build_screen_provider,
    csf_path,
)
from sat_descarga_masiva.composition.taxpayer_context import resolve_taxpayer
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.credentials.client_fiel import ClientFielResolver
from support.installation import build_installation, constancia_for

RFC = "AAA010101AAA"


class _NoPasswordVault:
    """A keyring that holds nothing, so the file is the only possible source."""

    def get(self, rfc: object) -> None:  # noqa: ARG002 - the port's shape
        return None

    def save(self, rfc: object, password: str) -> None:  # noqa: ARG002 - the port's shape
        raise AssertionError("the resolver must never write a password")

    def delete(self, rfc: object) -> None:  # noqa: ARG002 - the port's shape
        raise AssertionError("the resolver must never touch the stored password")


def _resolver(root: Path) -> ClientFielResolver:
    return ClientFielResolver(
        data_root=root,
        vault=_NoPasswordVault(),  # type: ignore[arg-type]
        loader=object(),  # type: ignore[arg-type]
        clock=lambda: datetime(2026, 11, 1, tzinfo=UTC),
    )


def _identity(root: Path) -> Path:
    return root / RFC / "identidad"


def _context(root: Path):
    context = resolve_taxpayer(root, RFC)
    assert hasattr(context, "paths")
    return context


def test_the_constancia_is_found_under_the_portal_name(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    (_identity(root) / "carta_situacion_fiscal.pdf").write_bytes(constancia_for(RFC))

    assert csf_path(_context(root)).name == "carta_situacion_fiscal.pdf"


def test_the_canonical_name_wins_when_both_exist(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    (_identity(root) / "carta_situacion_fiscal.pdf").write_bytes(b"otra")
    (_identity(root) / "constancia_situacion_fiscal.pdf").write_bytes(b"canonica")

    assert csf_path(_context(root)).name == "constancia_situacion_fiscal.pdf"


def test_the_canonical_path_is_answered_when_nothing_is_there(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    assert csf_path(_context(root)).name == "constancia_situacion_fiscal.pdf"


def test_the_password_file_is_used_when_the_keyring_has_none(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    clue = _identity(root) / f"{RFC}.clave.txt"
    clue.write_text("secreto de la fiel\r\n", encoding="utf-8")

    # Only the line ending is stripped: a password may legitimately end with a space.
    assert _resolver(root)._password(Rfc(RFC), clue.parent) == "secreto de la fiel"


def test_an_empty_password_file_is_a_named_refusal(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    (_identity(root) / f"{RFC}.clave.txt").write_text("", encoding="utf-8")

    with pytest.raises(SetupError) as error:
        _resolver(root)._password(Rfc(RFC), _identity(root))
    assert error.value.problem is SetupProblem.MISSING_PASSWORD


def test_no_password_anywhere_is_still_missing_password(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)

    with pytest.raises(SetupError) as error:
        _resolver(root)._password(Rfc(RFC), _identity(root))
    assert error.value.problem is SetupProblem.MISSING_PASSWORD


def test_importing_a_constancia_named_carta_persists_the_profile(tmp_path: Path) -> None:
    """The accountant's own filename is enough: no rename, and the régime appears at once."""
    from sat_descarga_masiva.application.ports.desktop_dialogs import FileChoice, FilePick

    root = build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    constancia = _identity(root) / "carta_situacion_fiscal.pdf"
    constancia.write_bytes(constancia_for(RFC))

    class _Picker:
        def choose_file(self, *, purpose: str, extensions: tuple[str, ...]):  # noqa: ARG002
            if purpose == "credential_csf":
                return FilePick(state=FileChoice.CHOSEN, path=str(constancia))
            return FilePick(state=FileChoice.CANCELLED)

    provider = build_screen_provider(
        workdir=tmp_path / "work",
        data_root=root,
        settings_path=tmp_path / "c.conf",
        file_dialog=_Picker(),
    )
    assert isinstance(provider, DesktopScreenProvider)
    try:
        provider.perform(
            ScreenName.CONFIGURE,
            ScreenAction.SAVE,
            values={"cliente": RFC, "carpeta_descargas": "descargas"},
        )
        # Choosing the constancia **is** its validation (§1): there is no second action, and
        # no button between *found* and *validated*.
        outcome = provider.perform(ScreenName.CONFIGURE, ScreenAction.PICK, values={"file": "csf"})
        values = {field.field: field.value for field in outcome.view.fields}
    finally:
        provider.close()

    assert outcome.accepted is True, outcome.detail
    assert outcome.detail == "csf_imported"
    assert values[CSF_STATE_FIELD] == "valid"
    assert values[RAZON_FIELD], "razón social comes from the constancia"
    assert values["regimen"], "the régimen is displayed with no Process run"
    # The same bytes, still under the accountant's own name: one document, not two.
    assert constancia.is_file()
    assert not (_identity(root) / "constancia_situacion_fiscal.pdf").exists()


def test_a_fault_while_validating_the_csf_still_returns_a_coded_refusal(tmp_path: Path) -> None:
    """The action must always *finish*: no silent hang, no indefinite loading state."""
    from sat_descarga_masiva.application.ports.desktop_dialogs import FileChoice, FilePick

    root = build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    constancia = _identity(root) / "carta_situacion_fiscal.pdf"
    constancia.write_bytes(constancia_for(RFC))

    class _Picker:
        def choose_file(self, *, purpose: str, extensions: tuple[str, ...]):  # noqa: ARG002
            return FilePick(state=FileChoice.CHOSEN, path=str(constancia))

    provider = build_screen_provider(
        workdir=tmp_path / "work",
        data_root=root,
        settings_path=tmp_path / "c.conf",
        file_dialog=_Picker(),
    )
    assert isinstance(provider, DesktopScreenProvider)

    def boom(context: object) -> object:
        raise RuntimeError("el almacenamiento se cayó")

    provider._onboarder = boom  # type: ignore[method-assign]
    try:
        provider.perform(
            ScreenName.CONFIGURE,
            ScreenAction.SAVE,
            values={"cliente": RFC, "carpeta_descargas": "descargas"},
        )
        # The fault has to surface on the action a person actually takes: the pick.
        outcome = provider.perform(ScreenName.CONFIGURE, ScreenAction.PICK, values={"file": "csf"})
    finally:
        provider.close()

    assert outcome.accepted is False
    assert outcome.detail == "csf_import_failed"
    assert [error.reason for error in outcome.errors] == ["csf_import_failed"]
    # The screen is still there to try again: a refusal, not a blank panel.
    assert outcome.view is not None
