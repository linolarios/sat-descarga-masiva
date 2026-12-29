"""M7: the configuration screen's store — what it loads, and what it may claim on a save.

Two properties, both about not lying to a person:

- a value a previous launch saved comes back, and a file this build did not write degrades to
  the defaults instead of refusing to start or half-loading a form;
- ``saved`` is said only when a file holds the value. With no path the store keeps the value in
  memory and says ``saved_for_session``, which is the difference between a configuration that
  survives the window and one that does not.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sat_descarga_masiva.composition.providers.desktop import SettingsStore
from sat_descarga_masiva.infrastructure.client_layout import known_clients

#: The fields a person actually types; the other two are read-only (see below).
VALUES = {
    "cliente": "BBB010101BBB",
    "carpeta_descargas": "cfdi 2026",
}

READ_ONLY = ("carpeta_datos", "regimen")


def _saved(tmp_path: Path) -> Path:
    """A store with a file, holding ``VALUES``."""
    path = tmp_path / "configuracion.conf"
    store = SettingsStore(path)
    assert store.save(dict(VALUES)) == ()
    return path


def test_a_save_is_read_back_by_the_next_launch(tmp_path: Path) -> None:
    path = _saved(tmp_path)

    again = SettingsStore(path)

    assert {name: again.values()[name] for name in VALUES} == VALUES
    assert again.durable is True


def test_a_store_with_no_path_is_explicitly_a_session(tmp_path: Path) -> None:
    store = SettingsStore()

    assert store.durable is False
    assert store.save(dict(VALUES)) == ()
    assert {name: store.values()[name] for name in VALUES} == VALUES, (
        "the value is kept — in memory, which is what it says"
    )


def test_unknown_and_malformed_lines_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "configuracion.conf"
    path.write_text(
        "# escrito a mano\ncliente=AAA010101AAA\nbasura\nsin_signo\n=solo valor\n",
        encoding="utf-8",
    )

    store = SettingsStore(path)

    assert store.values()["cliente"] == "AAA010101AAA"
    assert store.values()["carpeta_descargas"] == "descargas", "the default holds the field"
    assert set(store.values()) == set(SettingsStore.FIELDS)


def test_a_missing_field_keeps_its_default_and_the_client_starts_unchosen(
    tmp_path: Path,
) -> None:
    """``carpeta_descargas`` has a default; ``cliente``'s default is *no selection*.

    A name written in for the client would be a choice the file never made, and on a fresh
    installation it would be a name no folder answers to — the form would say one thing and
    the header another.
    """
    path = tmp_path / "configuracion.conf"
    path.write_text("carpeta_descargas=cfdi 2024\n", encoding="utf-8")

    store = SettingsStore(path)

    assert store.values()["carpeta_descargas"] == "cfdi 2024"
    assert store.values()["cliente"] == ""


def test_a_value_its_own_save_would_refuse_is_ignored(tmp_path: Path) -> None:
    """A corrupted file cannot put the store in a state it could never have written."""
    path = tmp_path / "configuracion.conf"
    path.write_text("cliente=\ncarpeta_descargas=../../etc\n", encoding="utf-8")

    store = SettingsStore(path)

    assert store.values()["carpeta_descargas"] == "descargas"


def test_an_unreadable_file_leaves_the_defaults(tmp_path: Path) -> None:
    directory = tmp_path / "configuracion.conf"
    directory.mkdir()  # a directory where a file was expected: the read fails

    store = SettingsStore(directory)

    assert store.values()["carpeta_descargas"] == "descargas"


def test_an_unwritable_path_is_refused_and_changes_nothing(tmp_path: Path) -> None:
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    store = SettingsStore(blocker / "configuracion.conf")
    before = store.values()

    errors = store.save(dict(VALUES))

    assert [error.reason for error in errors] == ["storage_unavailable"]
    assert store.values() == before


def test_every_field_a_save_writes_is_a_field_a_load_reads(tmp_path: Path) -> None:
    path = _saved(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()

    assert [line.split("=", 1)[0] for line in lines] == list(SettingsStore.FIELDS)


@pytest.mark.parametrize("field", SettingsStore.FIELDS)
def test_no_field_can_hold_a_secret_shape(tmp_path: Path, field: str) -> None:
    """The file is configuration: a password or a key has no field here to land in."""
    path = _saved(tmp_path)
    text = path.read_text(encoding="utf-8").lower()

    for forbidden in ("password", "contrasena", "contraseña", "private", ".key", ".cer"):
        assert forbidden not in text
    assert field in SettingsStore.FIELDS


# --- the two read-only fields ------------------------------------------------


@pytest.mark.parametrize("field", READ_ONLY)
def test_a_read_only_field_is_refused_in_a_submission(tmp_path: Path, field: str) -> None:
    """A page that still drew it as an input is told so, instead of being quietly obeyed."""
    store = SettingsStore(tmp_path / "configuracion.conf")

    errors = store.save({**VALUES, field: "anything"})

    assert [(error.field, error.reason) for error in errors] == [(field, "read_only")]


@pytest.mark.parametrize("field", READ_ONLY)
def test_a_read_only_field_is_drawn_as_read_only(tmp_path: Path, field: str) -> None:
    store = SettingsStore(tmp_path / "configuracion.conf")

    drawn = {entry.field: entry for entry in store.view().fields}

    assert drawn[field].read_only is True
    assert drawn["cliente"].read_only is False


def test_the_data_folder_is_stored_by_the_picker_and_shown_as_a_name(tmp_path: Path) -> None:
    """B5: the store keeps the path, the page gets the folder's *name*."""
    root = tmp_path / "datos"
    root.mkdir()
    store = SettingsStore(tmp_path / "configuracion.conf")

    assert store.choose_root(root) == ()
    assert store.root() == root

    shown = {entry.field: entry.value for entry in store.view().fields}
    assert shown["carpeta_datos"] == "datos"
    assert all(str(tmp_path) not in value for value in shown.values())


def test_a_chosen_folder_survives_the_window(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    root.mkdir()
    path = tmp_path / "configuracion.conf"
    SettingsStore(path).choose_root(root)

    assert SettingsStore(path).root() == root


def test_a_folder_that_cannot_be_the_root_is_refused(tmp_path: Path) -> None:
    file_path = tmp_path / "not-a-folder.txt"
    file_path.write_text("x", encoding="utf-8")
    store = SettingsStore(tmp_path / "configuracion.conf")

    errors = store.choose_root(file_path)

    assert [(error.field, error.reason) for error in errors] == [
        ("carpeta_datos", "not_a_directory")
    ]
    assert store.root() is None


def test_the_filesystem_root_is_too_broad_to_be_a_data_folder() -> None:
    store = SettingsStore()

    errors = store.choose_root(Path("/"))

    assert [error.reason for error in errors] == ["too_broad"]


def _frozen_at(monkeypatch: pytest.MonkeyPatch, program: Path) -> None:
    """Make this process look like the frozen build installed in ``program``."""
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(program / "SAT-Descarga-Masiva.exe"))


@pytest.mark.parametrize("inside", [".", "datos", "_internal/datos"])
def test_a_folder_inside_the_installed_program_cannot_hold_the_books(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, inside: str
) -> None:
    program = tmp_path / "Program Files" / "SAT-CFDI Contabilidad"
    chosen = program / inside
    chosen.mkdir(parents=True)
    _frozen_at(monkeypatch, program)
    store = SettingsStore()

    errors = store.choose_root(chosen)

    assert [error.reason for error in errors] == ["inside_installation"]
    assert store.root() is None


def test_a_sibling_of_the_installed_program_is_allowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = tmp_path / "Program Files" / "SAT-CFDI Contabilidad"
    sibling = tmp_path / "Program Files" / "SAT-CFDI Contabilidad datos"
    program.mkdir(parents=True)
    sibling.mkdir()
    _frozen_at(monkeypatch, program)
    store = SettingsStore()

    assert store.choose_root(sibling) == ()


def test_a_source_checkout_is_not_the_installed_program(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delattr("sys.frozen", raising=False)
    monkeypatch.setattr("sys.executable", str(tmp_path / "python"))
    store = SettingsStore()

    assert store.choose_root(tmp_path) == ()


# --- the readiness answer ----------------------------------------------------
#
# ``complete`` is what ``[V]``'s CONFIGURACIÓN check asks. It answers for a taxpayer the
# application can *act for*, which is not the same question as "is the field non-empty": a
# fresh installation holding one client works without anybody saving a selection, and an
# installation holding several works for none of them until one is chosen.


def _installation(tmp_path: Path, *clients: str) -> Path:
    """A data root holding client folders named the way §7 says they are named."""
    root = tmp_path / "datos"
    for name in clients:
        (root / name).mkdir(parents=True)
    return root


def test_the_only_client_is_not_complete_until_it_is_chosen(tmp_path: Path) -> None:
    """A lone folder is offered, not chosen: the configuration is complete once it is saved."""
    root = _installation(tmp_path, "AAA010101AAA")
    store = SettingsStore(tmp_path / "configuracion.conf", clients=lambda: known_clients(root))

    assert store.values()["cliente"] == ""
    assert store.complete() is False

    assert store.save({"cliente": "AAA010101AAA"}) == ()
    assert store.complete() is True


def test_two_clients_and_no_selection_is_not_complete(tmp_path: Path) -> None:
    """Two folders and nothing chosen is *ambiguous*, so the check does not claim otherwise."""
    root = _installation(tmp_path, "AAA010101AAA", "BBB010101BBB")
    store = SettingsStore(tmp_path / "configuracion.conf", clients=lambda: known_clients(root))

    assert store.complete() is False


def test_a_selection_whose_folder_is_gone_is_not_complete(tmp_path: Path) -> None:
    """The folder is the fact. A saved name whose folder left answers for nobody."""
    path = tmp_path / "configuracion.conf"
    root = _installation(tmp_path, "AAA010101AAA", "BBB010101BBB", "DDD010101DDD")
    store = SettingsStore(path, clients=lambda: known_clients(root))
    assert store.save({"cliente": "AAA010101AAA"}) == ()
    assert store.complete() is True

    (root / "AAA010101AAA").rmdir()

    assert store.values()["cliente"] == "AAA010101AAA", "the file says what it says"
    assert store.complete() is False, "and the check answers for what the disk holds"


def test_a_store_with_no_folder_source_judges_the_client_its_file_names() -> None:
    """A session store has no folders to read, so the value it holds is the whole answer."""
    store = SettingsStore()

    assert store.complete() is False, "nothing chosen yet"

    assert store.save({"cliente": "OTRO DESPACHO"}) == ()

    assert store.complete() is True
