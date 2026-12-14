"""Batch 3 (§2–§5): the accountant configures the taxpayer in ``[C]``, never via ``[P]``.

The mandatory lifecycle, proved end to end without ever running Process:

    empty root -> select taxpayer -> load CSF -> identity validated -> profile persisted
    -> razón social / persona / régimen / obligaciones displayed -> restart -> same state
    -> Download and Process explain exactly what is missing

The assertion that matters most is *zero Process runs*: a profile minted by ``[P]`` would
mean the responsibility never moved. ``provider.query(HISTORY)`` and the runs repository
read the same store the orchestrator writes, so "no rows" is a fact, not a hope.

Everything is synthetic: the committed demo constancia and the fixture constancia. No real
credentials, no SAT.
"""

from __future__ import annotations

from pathlib import Path

from fixtures.constancia_builder import build_constancia_bytes
from sat_descarga_masiva.application.ports.desktop_dialogs import FileChoice, FilePick
from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationView,
    DownloadView,
    HistoryView,
    ProcessView,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.providers.desktop import (
    CSF_FIELD,
    CSF_STATE_FIELD,
    RAZON_FIELD,
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc
from support.installation import build_installation, constancia_for

RFC = demo_assets.DEMO_RFC
OTHER_RFC = "BBB010101BBB"


class _Picker:
    """The window's file picker, answering with whatever path the test put in ``next_path``."""

    def __init__(self) -> None:
        self.next_path: Path | None = None
        #: How many times the window was asked to open a picker — a validation that needs a
        #: click would show up here.
        self.openings = 0

    def choose_file(self, *, purpose: str, extensions: tuple[str, ...]) -> FilePick:  # noqa: ARG002
        self.openings += 1
        if self.next_path is None:
            return FilePick(state=FileChoice.CANCELLED)
        return FilePick(state=FileChoice.CHOSEN, path=str(self.next_path))


def _provider(tmp_path: Path, picker: _Picker, db_path: Path) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=tmp_path / "datos",
        settings_path=tmp_path / "instalacion" / "configuracion.conf",
        file_dialog=picker,
        db_path=db_path,
        selected_client=RFC,
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _fields(view: ConfigurationView) -> dict[str, str]:
    return {field.field: field.value for field in view.fields}


def _ready(view: ConfigurationView) -> list[str]:
    return [item.item for item in view.readiness if item.ready]


def _item(view: ConfigurationView, name: str):  # noqa: ANN202 - a port dataclass
    return next(item for item in view.readiness if item.item == name)


def _select(provider: DesktopScreenProvider, rfc: str) -> None:
    outcome = provider.perform(
        ScreenName.CONFIGURE,
        ScreenAction.SAVE,
        values={"cliente": rfc, "carpeta_descargas": "descargas"},
    )
    assert outcome.accepted is True, outcome.detail


def _pick(provider: DesktopScreenProvider, kind: str):  # noqa: ANN202 - a port dataclass
    """Choose one file. Choosing a **constancia** is its import: the pick validates it (§1)."""
    return provider.perform(ScreenName.CONFIGURE, ScreenAction.PICK, values={"file": kind})


def _import_csf(provider: DesktopScreenProvider):  # noqa: ANN202 - a port dataclass
    """The separate import action the contract no longer requires.

    Kept on purpose: the picker is the only path an accountant has, and this asserts that a
    page that did send the old action still gets a coded answer instead of a silent no-op.
    """
    return provider.perform(ScreenName.CONFIGURE, ScreenAction.IMPORT, values={"kind": "csf"})


def test_configuration_creates_the_profile_without_any_process_run(tmp_path: Path) -> None:
    """The mandatory sequence, starting from an installation with no constancia yet."""
    build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    picker = _Picker()
    db = tmp_path / "sat.sqlite3"
    provider = _provider(tmp_path, picker, db)
    try:
        # 1. Nothing onboarded yet: no constancia, no profile, no régimen.
        before = provider.query(ScreenName.CONFIGURE)
        assert isinstance(before, ConfigurationView)
        assert _fields(before)[CSF_STATE_FIELD] == "missing"
        assert "csf" not in _ready(before)
        assert "regimen" not in _ready(before)
        assert _item(before, "csf").detail == "profile_missing"

        # 2./3./4. Select the taxpayer (the FIEL pair is the installer's, not this test's).
        _select(provider, RFC)

        # 5./6./7. Load the CSF: choosing the document parses it, validates the identity,
        # persists the profile and displays it. One action — no validate button exists.
        picked = tmp_path / "constancia_elegida.pdf"
        picked.write_bytes(constancia_for(RFC))
        picker.next_path = picked
        outcome = _pick(provider, "csf")

        assert outcome.accepted is True, outcome.detail
        assert outcome.detail == "csf_imported", "choosing the constancia is its validation"
        shown = outcome.view
        assert isinstance(shown, ConfigurationView)
        values = _fields(shown)
        assert values[RAZON_FIELD], "razón social comes from the constancia"
        assert values[CSF_STATE_FIELD] == "valid"
        assert values["regimen"], "the régimen is displayed without any Process run"
        assert {"csf", "regimen"} <= set(_ready(shown))

        # There is no separate validation step: the old import action, sent after the pick
        # already validated and consumed it, has nothing left to read and says so.
        stale = _import_csf(provider)
        assert stale.accepted is False
        assert stale.detail == "no_csf_chosen"

        # Zero Process executions: no run row exists for this taxpayer.
        history = provider.query(ScreenName.HISTORY)
        assert isinstance(history, HistoryView)
        assert history.records == ()
        assert provider.runs.for_client(Rfc(RFC)) == ()
    finally:
        provider.close()

    # 8./9. Restart: a new launch over the same installation restores the same state.
    restarted = _provider(tmp_path, _Picker(), db)
    try:
        again = restarted.query(ScreenName.CONFIGURE)
        assert isinstance(again, ConfigurationView)
        assert _fields(again)[RAZON_FIELD] == values[RAZON_FIELD]
        assert _fields(again)["regimen"] == values["regimen"]
        assert _fields(again)[CSF_STATE_FIELD] == "valid"
        assert _item(again, "csf").ready is True
    finally:
        restarted.close()


def test_a_constancia_already_on_disk_is_validated_without_any_click(tmp_path: Path) -> None:
    """§1: a detected constancia is parsed and validated as the screen is read.

    The installation holds a constancia; nobody picks it and nothing is pressed. Reading
    ``[C]`` is the whole action — and the picker is never opened.
    """
    build_installation(tmp_path / "datos", RFC, evidence=False)
    picker = _Picker()
    provider = _provider(tmp_path, picker, tmp_path / "sat.sqlite3")
    try:
        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)
        values = _fields(view)
        assert values[CSF_STATE_FIELD] == "valid"
        assert values[RAZON_FIELD]
        assert {"csf", "regimen"} <= set(_ready(view))
        assert provider.profiles.latest(Rfc(RFC)) is not None, "the profile was persisted"
        assert picker.openings == 0, "validation never asks a person to choose the file"
    finally:
        provider.close()


def test_a_constancia_of_another_taxpayer_is_refused_and_creates_nothing(tmp_path: Path) -> None:
    """An invalid identity is an explicit refusal, and it writes no profile."""
    build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    picker = _Picker()
    provider = _provider(tmp_path, picker, tmp_path / "sat.sqlite3")
    try:
        _select(provider, RFC)
        foreign = tmp_path / "ajena.pdf"
        foreign.write_bytes(constancia_for(OTHER_RFC))
        picker.next_path = foreign

        outcome = _pick(provider, "csf")

        assert outcome.accepted is False
        assert outcome.detail == "csf_rfc_mismatch"
        assert [(error.field, error.reason) for error in outcome.errors] == [
            (CSF_FIELD, "csf_rfc_mismatch")
        ]
        # The refusal is a fact about the installation, not a message: nothing was created.
        assert provider.profiles.latest(Rfc(RFC)) is None
        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)
        assert _fields(view)[RAZON_FIELD] == ""
        # The refused document is still named, with the reason it was refused: a screen that
        # said "nothing here" would hide what the person just did.
        assert _fields(view)[CSF_STATE_FIELD] == "csf_rfc_mismatch"
        assert _item(view, "csf").ready is False
    finally:
        provider.close()


def test_download_is_offered_without_a_chart_and_process_names_every_prerequisite(
    tmp_path: Path,
) -> None:
    """§3: the chart gates Process only, and ``[P]`` shows the whole checklist."""
    build_installation(tmp_path / "datos", RFC, chart=False, evidence=False)
    provider = _provider(tmp_path, _Picker(), tmp_path / "sat.sqlite3")
    try:
        _select(provider, RFC)
        download = provider.query(ScreenName.DOWNLOAD)
        assert isinstance(download, DownloadView)
        assert download.available is True, "downloading never consults the chart"

        process = provider.query(ScreenName.PROCESS)
        assert isinstance(process, ProcessView)
        assert process.available is False
        # The constancia was validated automatically, so the profile is *not* missing any
        # more: what `[P]` names is the chart and the evidence — and the chart is not why
        # Download is gated.
        assert set(process.blockers) == {"mapping_unavailable", "no_evidence"}
        assert process.blockers[0] == "mapping_unavailable"
    finally:
        provider.close()


def test_a_missing_constancia_is_reported_as_missing(tmp_path: Path) -> None:
    """§2's "if the CSF is missing, explain it clearly" — with the code the page names."""
    build_installation(tmp_path / "datos", RFC, csf=False, evidence=False)
    provider = _provider(tmp_path, _Picker(), tmp_path / "sqlite3.db")
    try:
        _select(provider, RFC)
        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)
        assert _fields(view)[CSF_STATE_FIELD] == "missing"
        assert _item(view, "csf").detail == "profile_missing"
    finally:
        provider.close()


def test_a_replaced_csf_is_not_ready_until_it_is_loaded_again(tmp_path: Path) -> None:
    """A constancia replaced behind the application's back is a mismatch, never a silent pass.

    Auto-validation is for the *first* configuration: a stored profile whose ``csf_hash`` is
    not the document on disk describes a source this installation can no longer prove it
    retained, so it is reported as ``csf_profile_mismatch``. Loading the replacement is what
    fixes it — and that load is validated automatically, with no separate action.
    """
    root = build_installation(tmp_path / "datos", RFC, evidence=False)
    picker = _Picker()
    provider = _provider(tmp_path, picker, tmp_path / "sqlite3.db")
    try:
        _select(provider, RFC)  # the on-disk constancia is validated here
        original = provider.query(ScreenName.CONFIGURE)
        assert isinstance(original, ConfigurationView)
        assert _item(original, "csf").ready is True

        # The document is replaced without telling the application.
        replacement = build_constancia_bytes(
            "Régimen Fiscal: 601 - General de Ley Personas Morales",
            rfc=RFC,
            persona="Persona Moral",
        )
        target = root / RFC / "identidad" / "constancia_situacion_fiscal.pdf"
        target.write_bytes(replacement)

        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)
        item = _item(view, "csf")
        assert item.ready is False
        assert item.detail == "csf_profile_mismatch"
        assert _fields(view)[CSF_STATE_FIELD] == "csf_profile_mismatch"

        # Loading the replacement validates it: one action, no validate button.
        chosen = tmp_path / "reemplazo.pdf"
        chosen.write_bytes(replacement)
        picker.next_path = chosen
        outcome = _pick(provider, "csf")
        assert outcome.accepted is True, outcome.detail
        assert outcome.detail == "csf_imported"
        assert isinstance(outcome.view, ConfigurationView)
        assert _item(outcome.view, "csf").ready is True
        assert _fields(outcome.view)[CSF_STATE_FIELD] == "valid"
    finally:
        provider.close()
