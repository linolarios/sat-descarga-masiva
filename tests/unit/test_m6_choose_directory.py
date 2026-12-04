"""P4: the data folder is chosen with the window's picker, and B5 is preserved (§B5).

The bootstrap rule this file pins: ``configuracion.conf`` lives in the *installation* directory,
so the folder it names can be found before the folder is known. The picker is the only way in —
the page never types or sees a path — and a candidate folder is **opened before it is saved**, so
a switch that cannot work leaves the working installation exactly as it was.

Everything here runs against the real provider over a real ``tmp_path``: a stand-in chooser is
the only double, because a native dialog is the one thing a test cannot open.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_dialogs import (
    DirectoryChoice,
    DirectoryPick,
)
from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationView,
    ScreenAction,
    ScreenName,
    ScreenOutcome,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    SettingsStore,
    build_screen_provider,
)
from support.installation import build_installation


class _Chooser:
    """A picker that answers what the test says: one folder, a cancel, or no dialog at all."""

    def __init__(self, answer: DirectoryPick) -> None:
        self._answer = answer
        self.asked: list[str] = []

    def choose(self, *, purpose: str) -> DirectoryPick:
        self.asked.append(purpose)
        return self._answer


def _chosen(path: Path) -> _Chooser:
    return _Chooser(DirectoryPick(state=DirectoryChoice.CHOSEN, path=str(path)))


def _provider(tmp_path: Path, chooser: object | None = None) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        settings_path=tmp_path / "configuracion" / "configuracion.conf",
        dialog=chooser,  # type: ignore[arg-type]
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _choose(provider: DesktopScreenProvider) -> ScreenOutcome:
    return provider.perform(ScreenName.CONFIGURE, ScreenAction.CHOOSE)


def _fields(outcome: ScreenOutcome) -> dict[str, str]:
    assert isinstance(outcome.view, ConfigurationView)
    return {field.field: field.value for field in outcome.view.fields}


# --- choosing ----------------------------------------------------------------


def test_a_chosen_folder_is_stored_and_shown_as_a_name(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos")
    provider = _provider(tmp_path, _chosen(root))

    outcome = _choose(provider)

    assert outcome.accepted is True, outcome.errors
    assert outcome.detail == "directory_chosen"
    assert _fields(outcome)["carpeta_datos"] == "datos"
    assert provider.root == root
    assert provider.settings.root() == root


def test_the_absolute_path_never_reaches_the_page(tmp_path: Path) -> None:
    """B5: the form carries the folder's *name*, and nothing else about where it lives."""
    root = build_installation(tmp_path / "datos")
    provider = _provider(tmp_path, _chosen(root))

    outcome = _choose(provider)

    assert isinstance(outcome.view, ConfigurationView)
    for field in outcome.view.fields:
        assert str(tmp_path) not in field.value
        assert "/" not in field.value


def test_the_store_keeps_the_path_because_the_page_cannot(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos")
    provider = _provider(tmp_path, _chosen(root))

    _choose(provider)

    stored = (tmp_path / "configuracion" / "configuracion.conf").read_text(encoding="utf-8")
    assert f"{SettingsStore.ROOT_FIELD}={root}" in stored


# --- the three answers a picker can give -------------------------------------


def test_a_cancelled_picker_changes_nothing(tmp_path: Path) -> None:
    provider = _provider(tmp_path, _Chooser(DirectoryPick(state=DirectoryChoice.CANCELLED)))

    outcome = _choose(provider)

    assert (outcome.accepted, outcome.detail) == (False, "directory_cancelled")
    assert provider.settings.root() is None


def test_a_window_that_cannot_open_a_dialog_says_so(tmp_path: Path) -> None:
    """The dev server and a headless launch have no dialog: an honest refusal, not a crash."""
    provider = _provider(tmp_path)

    outcome = _choose(provider)

    assert (outcome.accepted, outcome.detail) == (False, "directory_unavailable")


def test_a_folder_that_cannot_be_the_root_is_refused_with_its_reason(tmp_path: Path) -> None:
    blocker = tmp_path / "no-es-carpeta.txt"
    blocker.write_text("x", encoding="utf-8")
    provider = _provider(tmp_path, _chosen(blocker))

    outcome = _choose(provider)

    assert outcome.accepted is False
    assert [(error.field, error.reason) for error in outcome.errors] == [
        ("carpeta_datos", "not_a_directory")
    ]
    assert provider.settings.root() is None


# --- a failed switch leaves the working installation alone -------------------


def test_a_root_that_cannot_be_opened_is_not_saved(tmp_path: Path) -> None:
    """The candidate is opened *before* it is recorded, so there is no half-switched state."""
    good = build_installation(tmp_path / "datos")
    provider = _provider(tmp_path, _chosen(good))
    assert _choose(provider).accepted is True
    before = provider.root

    broken = tmp_path / "roto"
    broken.mkdir()
    (broken / "sat-descarga.sqlite3").mkdir()  # a directory where a database must be a file
    provider._dialog = _chosen(broken)  # type: ignore[attr-defined]

    outcome = _choose(provider)

    assert outcome.accepted is False
    assert outcome.detail == "storage_unavailable"
    assert provider.root == before, "the working root is still the one in force"
    assert provider.settings.root() == good


# --- the picker is remembered across launches --------------------------------


def test_the_chosen_folder_survives_a_restart(tmp_path: Path) -> None:
    root = build_installation(tmp_path / "datos")
    settings = tmp_path / "configuracion" / "configuracion.conf"
    first = build_screen_provider(
        workdir=tmp_path / "source", settings_path=settings, dialog=_chosen(root)
    )
    first.perform(ScreenName.CONFIGURE, ScreenAction.CHOOSE)
    first.close()

    second = build_screen_provider(workdir=tmp_path / "source", settings_path=settings)
    try:
        assert second.root == root
        fields = {field.field: field.value for field in second.query(ScreenName.CONFIGURE).fields}
        assert fields["carpeta_datos"] == "datos"
    finally:
        second.close()


def test_the_environment_variable_cannot_redirect_a_chosen_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A decision outranks an exported variable: the seed only answers a first run."""
    root = build_installation(tmp_path / "datos")
    settings = tmp_path / "configuracion" / "configuracion.conf"
    first = build_screen_provider(
        workdir=tmp_path / "source", settings_path=settings, dialog=_chosen(root)
    )
    first.perform(ScreenName.CONFIGURE, ScreenAction.CHOOSE)
    first.close()

    monkeypatch.setenv("SAT_DESCARGA_DATA_ROOT", str(tmp_path / "otra-carpeta"))
    second = build_screen_provider(workdir=tmp_path / "source", settings_path=settings)
    try:
        assert second.root == root
    finally:
        second.close()
