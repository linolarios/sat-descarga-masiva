"""§10a: the ``[A]`` screen's backend — generate, save, refuse, import, and independence.

Everything runs through the real `DesktopScreenProvider` over a real installation in a
``tmp_path``: the real `YamlChartDraftStore`, the real SQLite journal and the real
`YamlMappingProvider` that Process reads. The only double is the native file dialog.

What is pinned:

- **generate** writes the role-complete skeleton with no number invented, and never replaces a
  chart that exists (readable or not);
- **save** writes what was typed; a refused form changes nothing — not the bytes, not the
  version, not the directory — and names every faulty row;
- **import** validates the picked file before it writes anything, and ignores the file's own
  ``mapping_version`` (progression belongs to the persisted chart);
- **versioning** never reuses a version a posting already carries (D4);
- **independence**: ``[D]`` and the credentials ``INSTALL`` do not need a chart at all.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from sat_descarga_masiva.application.chart_draft import SEED_VERSION
from sat_descarga_masiva.application.ports.desktop_dialogs import FileChoice, FilePick
from sat_descarga_masiva.application.ports.desktop_screens import (
    AccountsView,
    DownloadView,
    ScreenAction,
    ScreenName,
    ScreenOutcome,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DEMO_RFC,
    MAPPINGS_DIR_NAME,
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.contabilidad.journal import (
    JournalEntryRecord,
    JournalLineRecord,
    LineSide,
    PostingState,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.infrastructure.mapping.yaml_mapping import YamlMappingProvider
from support.fiel import PASSWORD, write_pair
from support.installation import build_installation, seed_profiles

_CLIENT = Rfc(DEMO_RFC)
_BLANK_CHART_VERSION = "1"
_GOOD_IMPORT = (
    "mapping_version: 'ignored-legacy-2026.01'\n"
    "accounts:\n"
    "  ingresos: '401-009'\n"
    "  gasto: '601-009'\n"
    "classification:\n"
    "  '84111506': gasto\n"
)


class _Files:
    """A file dialog that answers what the test says."""

    def __init__(self, *answers: FilePick) -> None:
        self._answers = list(answers)

    def choose_file(self, *, purpose: str, extensions: tuple[str, ...] = ()) -> FilePick:
        return self._answers.pop(0) if self._answers else FilePick(state=FileChoice.CANCELLED)


def _picked(path: Path) -> FilePick:
    return FilePick(state=FileChoice.CHOSEN, path=str(path))


def _provider(
    tmp_path: Path, *, chart: bool = False, files: _Files | None = None
) -> DesktopScreenProvider:
    """A launch over an installation for the demo taxpayer; the chart is opt-in."""
    root = build_installation(tmp_path / "data", chart=chart)
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=root,
        selected_client=DEMO_RFC,
        file_dialog=files,  # type: ignore[arg-type]
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_profiles(provider.profiles, root)
    return provider


def _chart_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / MAPPINGS_DIR_NAME / f"{DEMO_RFC}.yaml"


def _view(outcome: ScreenOutcome) -> AccountsView:
    assert isinstance(outcome.view, AccountsView)
    return outcome.view


def _perform(
    provider: DesktopScreenProvider,
    action: ScreenAction,
    values: dict[str, str] | None = None,
) -> ScreenOutcome:
    return provider.perform(ScreenName.ACCOUNTS, action, values=values)


def _reasons(outcome: ScreenOutcome) -> dict[str, str]:
    return {error.field: error.reason for error in outcome.errors}


def _directory(tmp_path: Path) -> list[str]:
    return sorted(entry.name for entry in _chart_path(tmp_path).parent.iterdir())


def _posting(version: str) -> JournalEntryRecord:
    """One booked entry carrying ``version`` — what makes that version unavailable (D4)."""
    return JournalEntryRecord(
        entry_key=f"k-{version}",
        contributor_rfc=_CLIENT,
        source_uuid=Uuid("4e80345d-917f-40bb-a98f-4a73939353c5"),
        source_hash="a" * 64,
        rule_id="4.1",
        rule_version="1",
        mapping_version=version,
        policy_version="1",
        posting_state=PostingState.POSTED,
        entry_date=date(2026, 11, 30),
        recorded_at=datetime(2026, 11, 30, tzinfo=UTC),
        assumptions=(),
        lines=(
            JournalLineRecord(
                account_role=AccountRole.CLIENTES,
                line_key="total",
                ordinal=0,
                side=LineSide.DEBE,
                amount=NormalizedAmount(Decimal("116.00")),
                resolved_account="105-001",
            ),
        ),
    )


# --- the screen before there is a chart ----------------------------------------------------


def test_with_no_chart_the_screen_offers_to_generate_one(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        view = provider.query(ScreenName.ACCOUNTS)
    finally:
        provider.close()
    assert isinstance(view, AccountsView)
    assert (view.status, view.mapping_version, view.rows) == ("sin_catalogo", None, ())


# --- generate ------------------------------------------------------------------------------


def test_generate_writes_every_role_blank_and_invents_no_number(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        outcome = _perform(provider, ScreenAction.GENERATE)
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (True, "chart_generated")
    view = _view(outcome)
    assert view.status == "borrador"
    assert view.mapping_version == SEED_VERSION
    assert [row.role for row in view.rows] == [role.value for role in AccountRole]
    assert all(row.account == "" for row in view.rows)  # the Prime directive: no number invented
    # and what Process reads is that same file: a skeleton loads and resolves nothing
    mapping = YamlMappingProvider(_chart_path(tmp_path).parent).mapping_for(_CLIENT)
    assert mapping.accounts == {}


def test_generate_never_replaces_a_chart_that_exists(tmp_path: Path) -> None:
    provider = _provider(tmp_path, chart=True)
    before = _chart_path(tmp_path).read_bytes()
    try:
        outcome = _perform(provider, ScreenAction.GENERATE)
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (False, "catalogo_exists")
    assert _chart_path(tmp_path).read_bytes() == before


def test_generate_never_replaces_a_chart_it_cannot_read(tmp_path: Path) -> None:
    """An unreadable file is the only evidence of what somebody had: it is not overwritten."""
    provider = _provider(tmp_path)
    _chart_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    _chart_path(tmp_path).write_text("mapping_version: '1'\naccounts:\n  ingresos: '40", "utf-8")
    before = _chart_path(tmp_path).read_bytes()
    try:
        outcome = _perform(provider, ScreenAction.GENERATE)
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (False, "mapping_unavailable")
    assert _chart_path(tmp_path).read_bytes() == before
    assert _view(outcome).status == "sin_catalogo"


# --- save ----------------------------------------------------------------------------------


def test_save_writes_what_was_typed_and_the_engine_resolves_it(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        _perform(provider, ScreenAction.GENERATE)
        outcome = _perform(
            provider, ScreenAction.SAVE, {"ingresos": " 401-001 ", "gasto": "601-001"}
        )
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (True, "saved")
    view = _view(outcome)
    assert view.mapping_version == "2"  # the content changed once
    rows = {row.role: row.account for row in view.rows}
    assert rows["ingresos"] == "401-001"  # stripped
    assert rows["clientes"] == ""  # a role the form did not fill stays unassigned
    mapping = YamlMappingProvider(_chart_path(tmp_path).parent).mapping_for(_CLIENT)
    assert mapping.resolve(AccountRole.INGRESOS) == "401-001"
    assert mapping.resolve(AccountRole.GASTO) == "601-001"
    assert mapping.resolve(AccountRole.CLIENTES) is None


def test_saving_the_same_values_twice_does_not_move_the_version(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        first = _perform(provider, ScreenAction.SAVE, {"ingresos": "401"})
        again = _perform(provider, ScreenAction.SAVE, {"ingresos": "401"})
    finally:
        provider.close()
    assert _view(first).mapping_version == _view(again).mapping_version == "1"


def test_save_keeps_the_classification_a_person_already_made(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        # a chart with a classification, authored outside the accounts form
        _chart_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
        _chart_path(tmp_path).write_text(
            "mapping_version: '1'\naccounts:\n  ingresos: '401'\n"
            "classification:\n  '84111506': gasto\n",
            "utf-8",
        )
        outcome = _perform(provider, ScreenAction.SAVE, {"ingresos": "402"})
    finally:
        provider.close()

    assert outcome.accepted is True
    mapping = YamlMappingProvider(_chart_path(tmp_path).parent).mapping_for(_CLIENT)
    assert {clave: category.value for clave, category in mapping.classification.items()} == {
        "84111506": "gasto"
    }


def test_a_refused_save_names_every_faulty_row_and_changes_nothing(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        _perform(provider, ScreenAction.SAVE, {"ingresos": "401"})
        before = _chart_path(tmp_path).read_bytes()
        names_before = _directory(tmp_path)
        outcome = _perform(
            provider,
            ScreenAction.SAVE,
            {"ingresos": "999", "ingreso": "1", "gastos": "2"},  # two role names that do not exist
        )
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (False, "invalid_chart")
    assert _reasons(outcome) == {
        "cuenta.ingreso": "unknown_role",
        "cuenta.gastos": "unknown_role",
    }  # every fault, not the first
    assert _chart_path(tmp_path).read_bytes() == before  # not replaced, not touched
    assert _directory(tmp_path) == names_before  # no temporary file left behind
    assert _view(outcome).mapping_version == "1"  # the saved chart is what the screen shows


def test_save_refuses_to_overwrite_a_chart_it_cannot_read(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    _chart_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    _chart_path(tmp_path).write_text("- not a mapping\n", "utf-8")
    before = _chart_path(tmp_path).read_bytes()
    try:
        outcome = _perform(provider, ScreenAction.SAVE, {"ingresos": "401"})
    finally:
        provider.close()
    assert (outcome.accepted, outcome.detail) == (False, "mapping_unavailable")
    assert _chart_path(tmp_path).read_bytes() == before


def test_a_posted_version_is_never_reused_by_a_save(tmp_path: Path) -> None:
    """D4: a version a POSTED entry carries stays the property of what was booked then."""
    provider = _provider(tmp_path)
    try:
        _perform(provider, ScreenAction.GENERATE)  # the file says "1"
        provider._store().journal.append(_posting("6"))  # noqa: SLF001 - seeding the real journal
        outcome = _perform(provider, ScreenAction.SAVE, {"ingresos": "401"})
    finally:
        provider.close()
    assert _view(outcome).mapping_version == "7"


# --- import --------------------------------------------------------------------------------


def test_import_without_a_picked_file_is_refused(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    try:
        outcome = _perform(provider, ScreenAction.IMPORT)
    finally:
        provider.close()
    assert (outcome.accepted, outcome.detail) == (False, "file_missing")
    assert not _chart_path(tmp_path).exists()


def test_a_cancelled_pick_chooses_nothing(tmp_path: Path) -> None:
    provider = _provider(tmp_path, files=_Files(FilePick(state=FileChoice.CANCELLED)))
    try:
        outcome = _perform(provider, ScreenAction.PICK)
    finally:
        provider.close()
    assert (outcome.accepted, outcome.detail) == (False, "file_cancelled")


def test_import_ignores_the_files_own_version(tmp_path: Path) -> None:
    source = tmp_path / "otro" / "catalogo.yaml"
    source.parent.mkdir()
    source.write_text(_GOOD_IMPORT, "utf-8")
    provider = _provider(tmp_path, files=_Files(_picked(source)))
    try:
        picked = _perform(provider, ScreenAction.PICK)
        outcome = _perform(provider, ScreenAction.IMPORT)
        again = _perform(provider, ScreenAction.IMPORT)  # the pick is consumed by a success
    finally:
        provider.close()

    assert (picked.accepted, picked.detail) == (True, "file_chosen")
    assert (outcome.accepted, outcome.detail) == (True, "chart_imported")
    view = _view(outcome)
    assert view.mapping_version == "1"  # never the file's "ignored-legacy-2026.01"
    assert {row.role: row.account for row in view.rows}["ingresos"] == "401-009"
    assert "ignored-legacy" not in _chart_path(tmp_path).read_text("utf-8")
    assert (again.accepted, again.detail) == (False, "file_missing")


def test_importing_a_changed_chart_over_a_saved_one_is_one_version_forward(tmp_path: Path) -> None:
    source = tmp_path / "otro" / "catalogo.yaml"
    source.parent.mkdir()
    source.write_text(_GOOD_IMPORT, "utf-8")
    provider = _provider(tmp_path, files=_Files(_picked(source)))
    try:
        _perform(provider, ScreenAction.SAVE, {"ingresos": "401"})  # version "1"
        _perform(provider, ScreenAction.PICK)
        outcome = _perform(provider, ScreenAction.IMPORT)
    finally:
        provider.close()
    assert _view(outcome).mapping_version == "2"


@pytest.mark.parametrize(
    "text",
    [
        "mapping_version: '1'\naccounts:\n  ingreso: '401'\n",  # unknown role
        "mapping_version: '1'\naccounts: {}\nclassification:\n  '123': gasto\n",  # bad clave
        "mapping_version: '1'\naccounts:\n  ingresos: '40",  # truncated
        "accounts:\n  ingresos: '401'\n",  # no version
    ],
    ids=["unknown role", "malformed clave", "truncated", "no version"],
)
def test_an_invalid_file_is_refused_whole_and_the_saved_chart_survives(
    tmp_path: Path, text: str
) -> None:
    source = tmp_path / "otro" / "malo.yaml"
    source.parent.mkdir()
    source.write_text(text, "utf-8")
    provider = _provider(tmp_path, files=_Files(_picked(source)))
    try:
        _perform(provider, ScreenAction.SAVE, {"ingresos": "401"})
        before = _chart_path(tmp_path).read_bytes()
        names_before = _directory(tmp_path)
        _perform(provider, ScreenAction.PICK)
        outcome = _perform(provider, ScreenAction.IMPORT)
    finally:
        provider.close()

    assert (outcome.accepted, outcome.detail) == (False, "invalid_chart")
    assert _reasons(outcome) == {"catalogo": "invalid_chart"}
    assert _chart_path(tmp_path).read_bytes() == before
    assert _directory(tmp_path) == names_before


# --- independence: nothing else needs a chart ----------------------------------------------


def test_the_download_screen_does_not_depend_on_the_chart(tmp_path: Path) -> None:
    """``[D]`` reads the same view with no chart, and with a chart nobody can read."""
    provider = _provider(tmp_path)
    try:
        without = provider.query(ScreenName.DOWNLOAD)
        _chart_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
        _chart_path(tmp_path).write_text(
            "mapping_version: '1'\naccounts:\n  ingresos: '40", "utf-8"
        )
        broken = provider.query(ScreenName.DOWNLOAD)
    finally:
        provider.close()
    assert isinstance(without, DownloadView)
    assert without == broken


def test_installing_the_credentials_does_not_need_a_chart(tmp_path: Path) -> None:
    files = _Files()
    provider = _provider(tmp_path, files=files)
    cer, key = write_pair(tmp_path / "escritorio", rfc=DEMO_RFC)
    files._answers[:] = [_picked(cer), _picked(key)]  # noqa: SLF001 - the double this test built
    try:
        for kind in ("certificate", "private_key"):
            provider.perform(ScreenName.CONFIGURE, ScreenAction.PICK, values={"file": kind})
        outcome = provider.perform(
            ScreenName.CONFIGURE,
            ScreenAction.INSTALL,
            values={"credencial_rfc": DEMO_RFC, "credencial_password": PASSWORD},
        )
    finally:
        provider.close()
    assert not _chart_path(tmp_path).exists()  # there was no chart to lean on
    assert outcome.accepted is True, outcome.detail
