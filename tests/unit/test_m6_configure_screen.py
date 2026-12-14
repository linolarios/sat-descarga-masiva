"""M6-DESKTOP-UI step 3: Configurar validates, and a refusal changes nothing.

A configuration screen is the one place a surface *writes*: if it can claim a save that
did not happen, or store something it should not, every other promise this milestone
makes is worth less. So these tests are about the two failures that matter — an accepted
save that never landed, and a refused save that landed anyway — plus the boundary B5
draws around what a *folder name* may say.

Nothing here mocks the store: the store is the real one and the "file" is a temporary
path the test owns. ``build_screen_provider()`` builds the store the desktop actually
gets, which is what makes the session-scoped claim testable rather than asserted.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
    ScreenAction,
    ScreenName,
    ScreenOutcome,
    ScreenProvider,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    SettingsStore,
    build_screen_provider,
)

FORM = SettingsStore.FORM_FIELD


_WORKDIR: list[Path] = []


@pytest.fixture(autouse=True)
def _hermetic_workdir(tmp_path: Path) -> None:
    """Every provider built here writes into this test's ``tmp_path``, never into ``/tmp``."""
    _WORKDIR[:] = [tmp_path / "source"]


def _provider(**kwargs: object) -> DesktopScreenProvider:
    provider = build_screen_provider(workdir=_WORKDIR[0], **kwargs)  # type: ignore[arg-type]
    assert isinstance(provider, ScreenProvider)
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _values(provider: DesktopScreenProvider) -> dict[str, str]:
    return {field.field: field.value for field in provider.query(ScreenName.CONFIGURE).fields}


def _reasons(outcome: ScreenOutcome) -> dict[str, str]:
    return {error.field: error.reason for error in outcome.errors}


def _save(provider: DesktopScreenProvider, values: dict[str, str] | None) -> ScreenOutcome:
    return provider.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values=values)


# --- an empty form is not a save ---------------------------------------------


def test_a_save_with_no_values_is_refused() -> None:
    provider = _provider()
    before = _values(provider)

    outcome = _save(provider, None)

    assert outcome.accepted is False
    assert outcome.detail == "invalid_configuration"
    assert _reasons(outcome) == {FORM: "no_values"}
    assert _values(provider) == before, "a refused save must change nothing"


def test_an_empty_form_is_refused_too() -> None:
    """`{}` is the wire shape of a submitted form nobody filled in."""
    provider = _provider()

    outcome = _save(provider, {})

    assert outcome.accepted is False
    assert _reasons(outcome) == {FORM: "no_values"}


# --- validation: the field's own reason --------------------------------------


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("/home/linux/descargas", "absolute_path"),
        ("~/descargas", "absolute_path"),
        ("C:/descargas", "absolute_path"),
        ("../fuera", "traversal"),
        ("descargas/2026", "separator"),
        ("descargas\\2026", "separator"),
    ],
)
def test_a_host_path_is_refused_with_its_reason(value: str, reason: str) -> None:
    """B5: the value is a folder *name*; where it lives on this machine is not a setting."""
    provider = _provider()
    before = _values(provider)

    outcome = _save(provider, {"carpeta_descargas": value})

    assert outcome.accepted is False
    assert _reasons(outcome)["carpeta_descargas"] == reason
    assert _values(provider) == before


def test_a_plain_folder_name_is_accepted() -> None:
    provider = _provider()

    outcome = _save(provider, {"carpeta_descargas": "CFDI 2026"})

    assert outcome.accepted is True
    assert _values(provider)["carpeta_descargas"] == "CFDI 2026"


def test_every_refusal_is_reported_together() -> None:
    provider = _provider()

    outcome = _save(provider, {"cliente": "   ", "carpeta_descargas": "/tmp", "nope": "x"})

    assert _reasons(outcome) == {
        "carpeta_descargas": "absolute_path",
        "nope": "unknown_field",
    }, "every refusal travels at once, so one save reports them all"


# --- a refused save leaves the file alone ------------------------------------


def test_a_refused_save_does_not_touch_the_file(tmp_path: Path) -> None:
    path = tmp_path / "config" / "desktop.conf"
    path.parent.mkdir(parents=True)
    path.write_text("cliente=ORIGINAL\n", encoding="utf-8")
    store = SettingsStore(path)

    errors = store.save({"carpeta_descargas": "/etc"})

    assert errors
    assert path.read_text(encoding="utf-8") == "cliente=ORIGINAL\n"
    assert store.values()["carpeta_descargas"] != "/etc"


def test_a_store_that_cannot_be_written_refuses_and_changes_nothing(tmp_path: Path) -> None:
    """The write happens *first*: a file that cannot be written is not a saved value."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    store = SettingsStore(blocker / "config" / "desktop.conf")
    before = store.values()

    errors = store.save({"cliente": "OTRO DESPACHO"})

    assert [error.reason for error in errors] == ["storage_unavailable"]
    assert store.values() == before, "memory must not diverge from a file that was not written"


def test_a_valid_save_writes_every_field_in_order(tmp_path: Path) -> None:
    path = tmp_path / "config" / "desktop.conf"
    store = SettingsStore(path)

    assert store.save({"cliente": "OTRO DESPACHO"}) == ()

    lines = path.read_text(encoding="utf-8").splitlines()
    assert [line.split("=", 1)[0] for line in lines] == list(SettingsStore.FIELDS)
    assert "cliente=OTRO DESPACHO" in lines


# --- the probe is a question, not a write -----------------------------------


def test_the_writability_probe_creates_nothing(tmp_path: Path) -> None:
    """`[V]` asks whether a save could land; asking must not make the directory."""
    target = tmp_path / "never" / "created" / "desktop.conf"
    store = SettingsStore(target)

    assert store.writable() is True
    assert not (tmp_path / "never").exists(), "the probe created a directory"


def test_a_store_under_a_file_is_not_writable(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    assert SettingsStore(blocker / "desktop.conf").writable() is False


def test_the_session_store_is_always_writable() -> None:
    assert SettingsStore().writable() is True


# --- session scope, stated honestly -----------------------------------------


def test_nothing_is_persisted_across_launches() -> None:
    """The desktop store has no path: a save lives as long as the process does."""
    first = _provider()

    assert _save(first, {"carpeta_descargas": "otro despacho"}).accepted is True
    assert _values(first)["carpeta_descargas"] == "otro despacho"

    second = _provider()
    assert _values(second)["carpeta_descargas"] != "otro despacho", (
        "the demo must not claim persistence"
    )


def test_a_saved_value_is_reported_as_saved_for_the_session() -> None:
    provider = _provider()

    outcome = _save(provider, {"carpeta_descargas": "cfdi 2026"})

    assert outcome.accepted is True
    assert outcome.detail == "saved_for_session"
    assert outcome.view is not None, "the outcome carries the re-read screen"


# --- the client field is a choice --------------------------------------------


def test_the_client_field_offers_the_taxpayers_the_installation_holds(tmp_path: Path) -> None:
    """``cliente`` names a client folder, so the screen offers exactly those names."""
    root = tmp_path / "instalacion"
    for name in ("AAA010101AAA", "BBB010101BBB"):
        (root / name).mkdir(parents=True)
    provider = _provider(data_root=root, settings_path=tmp_path / "configuracion.conf")
    try:
        fields = {field.field: field for field in provider.query(ScreenName.CONFIGURE).fields}

        assert fields["cliente"].options == ("AAA010101AAA", "BBB010101BBB")
        assert [name for name, field in fields.items() if field.options] == ["cliente"]
    finally:
        provider.close()


def test_a_session_store_offers_no_choice_and_still_saves_free_text() -> None:
    """A launch with no installation to read keeps the form it always had."""
    provider = _provider()
    try:
        fields = {field.field: field for field in provider.query(ScreenName.CONFIGURE).fields}
        assert fields["cliente"].options == ()

        outcome = _save(provider, {"cliente": "ACME SA DE CV", "carpeta_descargas": "descargas"})

        assert outcome.accepted is True
    finally:
        provider.close()
