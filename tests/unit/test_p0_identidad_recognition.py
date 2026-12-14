"""P0: a FIEL already present in ``identidad/`` is shown without picking it again.

The accountant's installation already holds ``<data_root>/<RFC>/identidad/<RFC>.cer`` and
``.key`` (the layout ``client_layout`` documents). Configuration must read that folder and
draw the two names *before* anybody touches a picker; requiring a re-selection would mean the
application does not recognise its own installation.

Nothing here parses a key: the names come from the directory, and the password value is
always empty — a view that leaked key bytes or a secret would fail the last assertion.
"""

from __future__ import annotations

from pathlib import Path

from sat_descarga_masiva.application.ports.desktop_screens import ScreenAction, ScreenName
from sat_descarga_masiva.composition.providers.desktop import (
    CREDENTIAL_CERTIFICATE_FIELD,
    CREDENTIAL_KEY_FIELD,
    CREDENTIAL_PASSWORD_FIELD,
    DesktopScreenProvider,
    build_screen_provider,
)

RFC = "AAA010101AAA"


def _provider(tmp_path: Path) -> DesktopScreenProvider:
    root = tmp_path / "datos"
    provider = build_screen_provider(
        workdir=tmp_path / "work",
        data_root=root,
        settings_path=tmp_path / "c.conf",
        selected_client=RFC,
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _fields(provider: DesktopScreenProvider) -> dict[str, str]:
    view = provider.query(ScreenName.CONFIGURE)
    return {field.field: field.value for field in view.fields}


def test_the_installed_pair_is_named_without_any_pick(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    (root / RFC / "identidad").mkdir(parents=True, exist_ok=True)
    (root / RFC / "identidad" / f"{RFC}.cer").write_bytes(b"no se lee aqui")
    (root / RFC / "identidad" / f"{RFC}.key").write_bytes(b"PRIVATE KEY CONTENTS")
    provider = _provider(tmp_path)
    try:
        values = _fields(provider)
    finally:
        provider.close()

    assert values[CREDENTIAL_CERTIFICATE_FIELD] == f"{RFC}.cer"
    assert values[CREDENTIAL_KEY_FIELD] == f"{RFC}.key"


def test_a_half_pair_names_only_the_side_that_exists(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    (root / RFC / "identidad").mkdir(parents=True, exist_ok=True)
    (root / RFC / "identidad" / f"{RFC}.cer").write_bytes(b"no se lee aqui")
    provider = _provider(tmp_path)
    try:
        values = _fields(provider)
    finally:
        provider.close()

    assert values[CREDENTIAL_CERTIFICATE_FIELD] == f"{RFC}.cer"
    assert values[CREDENTIAL_KEY_FIELD] == ""


def test_the_view_never_carries_the_password_or_key_material(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    (root / RFC / "identidad").mkdir(parents=True, exist_ok=True)
    (root / RFC / "identidad" / f"{RFC}.cer").write_bytes(b"certificado")
    (root / RFC / "identidad" / f"{RFC}.key").write_bytes(b"PRIVATE KEY CONTENTS")
    provider = _provider(tmp_path)
    try:
        view = provider.query(ScreenName.CONFIGURE)
        outcome = provider.perform(
            ScreenName.CONFIGURE, ScreenAction.PICK, values={"file": "certificate"}
        )
    finally:
        provider.close()

    drawn = " ".join(f"{field.value}" for field in view.fields)
    assert "PRIVATE KEY" not in drawn
    assert "BEGIN" not in drawn
    password = next(f for f in view.fields if f.field == CREDENTIAL_PASSWORD_FIELD)
    assert password.value == ""
    assert password.secret is True
    assert outcome.accepted is False  # no dialog in this launch: a refusal, never a crash
