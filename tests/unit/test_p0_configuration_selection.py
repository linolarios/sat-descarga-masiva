"""P0 regression: ``[C]`` shows *one* taxpayer's configuration, and says which one.

The seven checks the user asked for, at the boundary that owns the answers. Five are the
application's (the real ``DesktopScreenProvider`` over a real installation on disk):

1. an existing single taxpayer is displayed as the selection — no folder picker required;
2. no taxpayer at all is an *explicit* empty selection, not a missing row;
3. several taxpayers are offered unambiguously, and the chosen one is the one stored;
4. switching taxpayers refreshes every displayed file and status;
5. no credential or constancia information leaks from one taxpayer to the next.

The other two — the header sentence and the disappearing loading line — are drawing
decisions, so they live in ``desktop/test/screen_spec_tests.js`` against the shipped
``screens.js``.
"""

from __future__ import annotations

from pathlib import Path

from fixtures.constancia_builder import build_constancia_bytes
from sat_descarga_masiva.application.ports.desktop_dialogs import FileChoice, FilePick
from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationView,
    ScreenAction,
    ScreenName,
    ScreenOutcome,
)
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.providers.desktop import (
    CREDENTIAL_CERTIFICATE_FIELD,
    CREDENTIAL_KEY_FIELD,
    CREDENTIAL_PASSWORD_FIELD,
    CREDENTIAL_RFC_FIELD,
    CSF_FIELD,
    CSF_STATE_FIELD,
    RAZON_FIELD,
    DesktopScreenProvider,
    build_screen_provider,
)
from support.installation import build_installation

RFC = demo_assets.DEMO_RFC
OTHER_RFC = "BBB010101BBB"

#: The two canonical names a constancia may have (§ the SAT portal's own). Giving each
#: taxpayer a different one is how this module proves the *displayed document* follows the
#: selection instead of staying on whoever was read first.
CANONICAL = "constancia_situacion_fiscal.pdf"
PORTAL = "carta_situacion_fiscal.pdf"


class _Picker:
    """The window's file picker, answering with ``next_path`` and counting how often it opened."""

    def __init__(self) -> None:
        self.next_path: Path | None = None
        self.openings = 0

    def choose_file(self, *, purpose: str, extensions: tuple[str, ...]) -> FilePick:  # noqa: ARG002
        self.openings += 1
        if self.next_path is None:
            return FilePick(state=FileChoice.CANCELLED)
        return FilePick(state=FileChoice.CHOSEN, path=str(self.next_path))


def _provider(tmp_path: Path, root: Path, picker: _Picker | None = None) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=root,
        settings_path=tmp_path / "instalacion" / "configuracion.conf",
        file_dialog=picker or _Picker(),
        db_path=tmp_path / "sat.sqlite3",
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _fields(view: ConfigurationView) -> dict[str, str]:
    return {field.field: field.value for field in view.fields}


def _field(view: ConfigurationView, name: str):  # noqa: ANN202 - a port dataclass
    return next(field for field in view.fields if field.field == name)


def _select(provider: DesktopScreenProvider, rfc: str) -> ScreenOutcome:
    outcome = provider.perform(
        ScreenName.CONFIGURE,
        ScreenAction.SAVE,
        values={"cliente": rfc, "carpeta_descargas": "descargas"},
    )
    assert outcome.accepted is True, outcome.detail
    return outcome


def _pick(provider: DesktopScreenProvider, kind: str) -> ScreenOutcome:
    return provider.perform(ScreenName.CONFIGURE, ScreenAction.PICK, values={"file": kind})


def _two_taxpayers(root: Path, *, charts: tuple[bool, bool] = (True, True)) -> Path:
    """A and B, each with their own constancia — and, per taxpayer, their own chart.

    B's constancia states a different régime (612, a física), so a screen that kept A's
    reported values under B's name fails on a *value*, not only on a missing file.
    """
    build_installation(root, RFC, evidence=False, chart=charts[0])
    build_installation(root, OTHER_RFC, csf=False, evidence=False, chart=charts[1])
    (root / OTHER_RFC / "identidad" / PORTAL).write_bytes(
        build_constancia_bytes(
            "Régimen Fiscal: 612 - Personas Físicas con Actividades Empresariales",
            rfc=OTHER_RFC,
            persona="Persona Física",
        )
    )
    return root


def test_a_single_taxpayer_is_offered_and_selected_only_by_an_explicit_choice(
    tmp_path: Path,
) -> None:
    """§1: one folder is offered, never chosen for the person.

    The neutral state shows the folder as an option and nothing of the taxpayer; choosing
    it (no folder picker involved) is what displays it as the selection.
    """
    root = build_installation(tmp_path / "datos", RFC, evidence=False)
    picker = _Picker()
    provider = _provider(tmp_path, root, picker)
    try:
        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)

        cliente = _field(view, "cliente")
        assert cliente.options == (RFC,), "the dropdown offers the folder that exists"
        assert cliente.value == "", "but a folder that exists is not a choice"
        assert cliente.read_only is False, "a choice, not a reported value"
        assert _field(view, "carpeta_datos").action == "folder", "the folder has a picker"

        _select(provider, RFC)

        chosen = provider.query(ScreenName.CONFIGURE)
        assert isinstance(chosen, ConfigurationView)
        assert _field(chosen, "cliente").value == RFC, "chosen, so now it is the selection"
        assert picker.openings == 0, "selecting a taxpayer never asks for the folder"
    finally:
        provider.close()


def test_with_no_taxpayer_the_selection_is_explicitly_empty(tmp_path: Path) -> None:
    """§2: no taxpayer is a *stated* empty selection, not a row that quietly disappeared.

    The page draws the field's first option as `SIN SELECCIONAR`; a screen that omitted the
    row instead would leave a person with nothing to look at and no way to tell whether the
    installation is empty or the panel forgot the field.
    """
    empty = tmp_path / "vacio"
    empty.mkdir()
    provider = _provider(tmp_path, empty)
    try:
        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)

        names = [field.field for field in view.fields]
        assert names.count("cliente") == 1, "the selection row is drawn, not omitted"
        cliente = _field(view, "cliente")
        assert cliente.value == "", "nothing is selected…"
        assert cliente.options == (), "…and there is nothing to select"
        assert _fields(view)[CSF_STATE_FIELD] == "missing"
        assert _fields(view)[RAZON_FIELD] == ""
    finally:
        provider.close()


def test_several_taxpayers_are_offered_and_the_chosen_one_is_the_stored_one(
    tmp_path: Path,
) -> None:
    """§3: a closed list, one empty entry, and the saved choice is what the screen reports."""
    root = _two_taxpayers(tmp_path / "datos")
    provider = _provider(tmp_path, root)
    try:
        view = provider.query(ScreenName.CONFIGURE)
        assert isinstance(view, ConfigurationView)
        cliente = _field(view, "cliente")
        assert cliente.options == (RFC, OTHER_RFC), "both folders, in one unambiguous list"
        assert cliente.value == "", "two taxpayers and none chosen is 'nothing selected'"

        chosen = _select(provider, OTHER_RFC)
        assert isinstance(chosen.view, ConfigurationView)
        assert _field(chosen.view, "cliente").value == OTHER_RFC
        assert _field(chosen.view, "cliente").options == (RFC, OTHER_RFC)

        # And the other one is still reachable: a selection is not a one-way door.
        switched = _select(provider, RFC)
        assert isinstance(switched.view, ConfigurationView)
        assert _field(switched.view, "cliente").value == RFC
    finally:
        provider.close()


def test_switching_taxpayers_refreshes_every_displayed_file_and_status(tmp_path: Path) -> None:
    """§4: the same screen, re-read, describes the newly selected taxpayer — all of it.

    Each taxpayer differs in *both* a document name and a prerequisite (B has no chart), so a
    screen that kept any value from the previous selection fails: selecting the first one
    again has to restore its snapshot exactly.
    """
    root = _two_taxpayers(tmp_path / "datos", charts=(True, False))
    provider = _provider(tmp_path, root)
    try:
        first = _select(provider, RFC).view
        assert isinstance(first, ConfigurationView)
        before = _fields(first)
        assert before[CSF_FIELD] == CANONICAL
        assert before[CSF_STATE_FIELD] == "valid"
        assert "catalogo" in [item.item for item in first.readiness if item.ready]

        second = _select(provider, OTHER_RFC).view
        assert isinstance(second, ConfigurationView)
        after = _fields(second)
        assert after[CSF_FIELD] == PORTAL, "the displayed document is B's, not A's"
        assert after[CSF_STATE_FIELD] == "valid", "B was validated on arrival"
        assert after[RAZON_FIELD] and after[RAZON_FIELD] != before[RAZON_FIELD]
        assert after["regimen"] and after["regimen"] != before["regimen"]
        catalogo = next(item for item in second.readiness if item.item == "catalogo")
        assert catalogo.ready is False, "B has no chart, and the status says so"
        assert catalogo.detail == "mapping_unavailable"

        back = _select(provider, RFC).view
        assert isinstance(back, ConfigurationView)
        assert _fields(back) == before, "selecting A again restores A's screen exactly"
        assert back.readiness == first.readiness
    finally:
        provider.close()


def test_no_credential_or_constancia_information_leaks_between_taxpayers(tmp_path: Path) -> None:
    """§5: what was picked for A is never shown — nor submitted — under B.

    The picked `.cer`/`.key` are this window's scratch values for *one* taxpayer, and the
    constancia the form names is the one in **that** taxpayer's folder. A switch has to drop
    all of it, or the screen would offer to install B with A's pair.
    """
    root = _two_taxpayers(tmp_path / "datos")
    picker = _Picker()
    provider = _provider(tmp_path, root, picker)
    try:
        _select(provider, RFC)
        certificate = tmp_path / "elegido" / "AAA010101AAA.cer"
        key = tmp_path / "elegido" / "AAA010101AAA.key"
        certificate.parent.mkdir(parents=True)
        certificate.write_bytes(b"a certificate this test never opens")
        key.write_bytes(b"a key this test never opens")

        picker.next_path = certificate
        assert _pick(provider, "certificate").accepted is True
        picker.next_path = key
        assert _pick(provider, "private_key").accepted is True

        mine = provider.query(ScreenName.CONFIGURE)
        assert isinstance(mine, ConfigurationView)
        held = _fields(mine)
        assert held[CREDENTIAL_CERTIFICATE_FIELD] == certificate.name
        assert held[CREDENTIAL_KEY_FIELD] == key.name
        razon_a = held[RAZON_FIELD]

        # A typed RFC belongs to the taxpayer it was typed for, exactly like the two files.
        picker.next_path = None
        provider.perform(
            ScreenName.CONFIGURE,
            ScreenAction.PICK,
            values={"file": "certificate", CREDENTIAL_RFC_FIELD: RFC},
        )

        switched = _select(provider, OTHER_RFC).view
        assert isinstance(switched, ConfigurationView)
        theirs = _fields(switched)

        assert theirs[CREDENTIAL_CERTIFICATE_FIELD] == "", "A's .cer is not offered to B"
        assert theirs[CREDENTIAL_KEY_FIELD] == "", "A's .key is not offered to B"
        assert theirs[CREDENTIAL_RFC_FIELD] == OTHER_RFC, "the typed RFC followed the switch"
        assert theirs[CREDENTIAL_PASSWORD_FIELD] == "", "no password is ever read back"
        assert theirs[RAZON_FIELD] and theirs[RAZON_FIELD] != razon_a
        assert theirs[CSF_FIELD] == PORTAL

        every_value = " ".join(theirs.values())
        for leaked in (certificate.name, key.name, str(certificate), str(key), razon_a, CANONICAL):
            assert leaked not in every_value, f"{leaked!r} leaked into the other taxpayer's form"
    finally:
        provider.close()
