"""M7: one storage directory, three paths that must agree, and a folder nobody may select.

The database, ``configuracion.conf`` and ``output/`` are three halves of one decision. Deriving
them independently is how a launch ends up durable in one file and session-only in the others —
reporting itself as persistent while quietly forgetting the configuration — so the composition
root resolves the directory once and every path follows it, whichever environment variable
named it.

The last section is the mirror image: because ``output/`` now lives *inside* the data root, it
sits among the client folders, and a directory the application writes to is not a taxpayer.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import ScreenAction, ScreenName
from sat_descarga_masiva.application.setup import SetupError
from sat_descarga_masiva.composition import desktop as root
from sat_descarga_masiva.infrastructure.client_layout import (
    OUTPUT_DIR_NAME,
    discover_clients,
    resolve_client,
)

VALUES = {
    "cliente": "AAA010101AAA",
    "carpeta_descargas": "descargas",
    "ejercicio": "2026",
    "regimen": "GENERAL",
}


@pytest.fixture(autouse=True)
def _no_inherited_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither variable leaks in from the machine running the suite."""
    monkeypatch.delenv(root.DATA_ROOT_ENV, raising=False)
    monkeypatch.delenv(root.DB_PATH_ENV, raising=False)


# --- the three paths follow one directory ------------------------------------


def test_a_data_root_alone_puts_the_database_the_settings_and_the_reports_under_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(root.DATA_ROOT_ENV, str(tmp_path))

    assert root.storage_directory() == tmp_path
    assert root.database_path() == tmp_path / root.DB_FILE_NAME
    assert root.settings_path() == tmp_path / root.SETTINGS_FILE_NAME
    assert root.output_directory() == tmp_path / OUTPUT_DIR_NAME


def test_a_database_path_alone_puts_the_settings_and_the_reports_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The override names the database; it must not leave the other two without a home."""
    named = tmp_path / "elsewhere" / "install.sqlite3"
    monkeypatch.setenv(root.DB_PATH_ENV, str(named))

    assert root.database_path() == named, "an explicit path is used exactly as given"
    assert root.storage_directory() == named.parent
    assert root.settings_path() == named.parent / root.SETTINGS_FILE_NAME
    assert root.output_directory() == named.parent / OUTPUT_DIR_NAME


def test_both_variables_keep_the_database_where_it_was_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "installation"
    named = tmp_path / "ops" / "db.sqlite3"
    monkeypatch.setenv(root.DATA_ROOT_ENV, str(data))
    monkeypatch.setenv(root.DB_PATH_ENV, str(named))

    assert root.database_path() == named
    assert root.storage_directory() == data
    assert root.settings_path() == data / root.SETTINGS_FILE_NAME
    assert root.output_directory() == data / OUTPUT_DIR_NAME


def test_neither_variable_means_a_session_and_no_path_at_all() -> None:
    assert root.storage_directory() is None
    assert root.database_path() is None
    assert root.settings_path() is None
    assert root.output_directory() is None


def test_a_persisted_launch_always_has_a_durable_settings_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The invariant this correction exists for, asserted for every combination."""
    combinations = [
        {},
        {root.DATA_ROOT_ENV: str(tmp_path / "a")},
        {root.DB_PATH_ENV: str(tmp_path / "b" / "db.sqlite3")},
        {root.DATA_ROOT_ENV: str(tmp_path / "c"), root.DB_PATH_ENV: str(tmp_path / "d" / "db")},
    ]
    for environment in combinations:
        for name in (root.DATA_ROOT_ENV, root.DB_PATH_ENV):
            monkeypatch.delenv(name, raising=False)
        for name, value in environment.items():
            monkeypatch.setenv(name, value)

        database = root.database_path()
        if database is None:
            assert root.settings_path() is None
            assert root.output_directory() is None
            continue
        settings = root.settings_path()
        output = root.output_directory()
        assert settings is not None, environment
        assert output is not None, environment
        assert settings.parent == root.storage_directory() == output.parent


# --- a launch writes where it said it would ----------------------------------


def test_a_launch_with_a_data_root_reports_and_writes_persistence_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(root.DATA_ROOT_ENV, str(tmp_path))
    # ``cliente`` names a client folder (§7), so the installation this launch reads holds
    # the one the save selects: the store refuses an RFC no folder answers to.
    (tmp_path / VALUES["cliente"]).mkdir()
    screens = root.build_screen_provider()
    try:
        state = root.build_provider(screens=screens).app_state()
        outcome = screens.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values=VALUES)
    finally:
        screens.close()

    assert state.persistence.value == "persisted"
    assert outcome.accepted is True
    assert outcome.detail == "saved", "a file holds it, so the screen says so"
    assert (tmp_path / root.SETTINGS_FILE_NAME).is_file()
    assert (tmp_path / root.DB_FILE_NAME).is_file()


def test_a_demo_launch_keeps_nothing_even_with_a_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(root.DATA_ROOT_ENV, str(tmp_path))
    screens = root.build_screen_provider(demo=True)
    try:
        outcome = screens.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values=VALUES)
    finally:
        screens.close()

    assert outcome.detail == "saved_for_session"
    assert not (tmp_path / root.DB_FILE_NAME).exists()
    assert not (tmp_path / root.SETTINGS_FILE_NAME).exists()


# --- output/ is not a taxpayer ------------------------------------------------


def test_discover_clients_never_reports_the_output_directory(tmp_path: Path) -> None:
    (tmp_path / "AAA010101AAA").mkdir()
    (tmp_path / "BBB010101BBB").mkdir()
    output = tmp_path / OUTPUT_DIR_NAME
    output.mkdir()
    (output / "AAA010101AAA_202611.xlsx").write_bytes(b"report")

    assert discover_clients(tmp_path) == ("AAA010101AAA", "BBB010101BBB")


def test_the_output_directory_cannot_be_resolved_as_a_client(tmp_path: Path) -> None:
    (tmp_path / OUTPUT_DIR_NAME).mkdir()

    with pytest.raises(SetupError):
        resolve_client(tmp_path, OUTPUT_DIR_NAME)


def test_discovery_still_refuses_hidden_folders_and_stray_files(tmp_path: Path) -> None:
    (tmp_path / "AAA010101AAA").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "nota.txt").write_text("x", encoding="utf-8")

    assert discover_clients(tmp_path) == ("AAA010101AAA",)
