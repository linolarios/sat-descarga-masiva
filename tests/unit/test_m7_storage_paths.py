"""M7: the settings file and the data root are two decisions, and neither implies the other.

The bootstrap problem this file pins: ``configuracion.conf`` records *which folder* holds the
taxpayer data, so it cannot live in that folder — a launch that did not already know the root
could never find the file that tells it. So:

- ``installation_directory()`` answers **always**, from the environment or the platform's own
  configuration directory, and the settings file lives there;
- ``data_root()`` is the saved choice, falling back to ``SAT_DESCARGA_DATA_ROOT`` only as a
  first-run seed;
- the database and ``output/`` follow the chosen root, never the settings file.

The last section is the mirror image: because ``output/`` lives *inside* the data root, it sits
among the client folders, and a directory the application writes to is not a taxpayer.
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
}


@pytest.fixture(autouse=True)
def _no_inherited_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No variable leaks in from the machine running the suite — including the install dir."""
    monkeypatch.delenv(root.DATA_ROOT_ENV, raising=False)
    monkeypatch.delenv(root.DB_PATH_ENV, raising=False)
    monkeypatch.setenv(root.INSTALL_DIR_ENV, str(tmp_path / "instalacion-config"))


# --- the settings file never lives under the data root ----------------------


def test_the_settings_file_lives_in_the_installation_directory_not_the_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "datos"
    data.mkdir()
    monkeypatch.setenv(root.DATA_ROOT_ENV, str(data))

    assert root.settings_path() == tmp_path / "instalacion-config" / root.SETTINGS_FILE_NAME
    assert root.settings_path().parent != data
    assert not root.settings_path().is_relative_to(data)


def test_the_installation_directory_always_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no environment at all it is the platform's place for application state."""
    monkeypatch.delenv(root.INSTALL_DIR_ENV, raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    here = root.installation_directory()

    assert here.name == root.APP_DIR_NAME
    assert here.parent == Path.home() / ".config"


def test_an_explicit_install_directory_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(root.INSTALL_DIR_ENV, str(tmp_path / "portable"))

    assert root.installation_directory() == tmp_path / "portable"


# --- the data root: saved beats seeded --------------------------------------


def test_a_saved_root_wins_over_the_environment_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder chosen in ``[C]`` is a decision; an exported variable cannot redirect it."""
    monkeypatch.setenv(root.DATA_ROOT_ENV, str(tmp_path / "semilla"))

    assert root.data_root(str(tmp_path / "elegido")) == tmp_path / "elegido"


def test_the_environment_seeds_only_a_first_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(root.DATA_ROOT_ENV, "/tmp/semilla")

    assert root.data_root(None) == Path("/tmp/semilla")
    assert root.data_root("") == Path("/tmp/semilla")
    assert root.data_root("   ") == Path("/tmp/semilla")


def test_with_neither_there_is_no_root_at_all(monkeypatch: pytest.MonkeyPatch) -> None:
    assert root.data_root(None) is None


# --- the database and the reports follow the root ---------------------------


def test_the_database_and_the_reports_live_under_the_root(tmp_path: Path) -> None:
    data = tmp_path / "datos"

    assert root.database_path(data) == data / root.DB_FILE_NAME
    assert root.output_directory(data) == data / OUTPUT_DIR_NAME
    assert root.database_path(None) is None
    assert root.output_directory(None) is None


def test_an_explicit_database_path_names_a_file_and_no_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The override cannot imply a root: the two decisions stay independent."""
    named = tmp_path / "ops" / "db.sqlite3"
    monkeypatch.setenv(root.DB_PATH_ENV, str(named))

    assert root.database_path(tmp_path / "datos") == named
    assert root.data_root(None) is None
    assert root.settings_path().parent == tmp_path / "instalacion-config"


# --- a launch writes where it said it would ----------------------------------


def test_a_launch_with_a_data_root_reports_and_writes_persistence_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "datos"
    data.mkdir()
    monkeypatch.setenv(root.DATA_ROOT_ENV, str(data))
    # ``cliente`` names a client folder (§7), so the installation this launch reads holds the
    # one the save selects: the store refuses an RFC no folder answers to.
    (data / VALUES["cliente"]).mkdir()
    screens = root.build_screen_provider()
    try:
        state = root.build_provider(screens=screens).app_state()
        outcome = screens.perform(ScreenName.CONFIGURE, ScreenAction.SAVE, values=VALUES)
    finally:
        screens.close()

    assert state.persistence.value == "persisted"
    assert outcome.accepted is True, outcome.errors
    assert outcome.detail == "saved", "a file holds it, so the screen says so"
    # The settings file is in the install directory; the ledger follows the data root.
    assert root.settings_path().is_file()
    assert not (data / root.SETTINGS_FILE_NAME).exists()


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
    assert not root.settings_path().exists()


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
