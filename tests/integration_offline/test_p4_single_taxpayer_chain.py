"""P4, tier-2: one taxpayer, end to end, from a folder a person chose (§7, §B5, §6).

The accountant's first real workflow, on disk and through the real provider:

1. a data folder exists with one taxpayer's ``identidad/`` and a chart at ``mappings/``;
2. the folder is **chosen with the picker** — not with an environment variable — and the
   settings file that records it lives in the installation directory;
3. evidence is seeded through the approved CLI, which writes the raw package and extracts it;
4. ``[P]`` runs the flow over *that* taxpayer's evidence and reports the run it persisted;
5. the workbook lands in ``<root>/output`` and the row is in ``<root>/sat-descarga.sqlite3``;
6. a second launch, with no seed and no picker, still knows the folder.

The only doubles are the SAT gateway (no socket) and the folder dialog (a native modal cannot
be opened in a test). Every store, parser, extractor and sink is the production one.
"""

from __future__ import annotations

import time
from pathlib import Path

from fixtures.package_builder import build_package_bytes
from sat_descarga_masiva.application.ports.desktop_dialogs import (
    DirectoryChoice,
    DirectoryPick,
)
from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationView,
    HistoryView,
    ProcessView,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.composition.seed_evidence import seed
from sat_descarga_masiva.domain.model.pipeline_run import PipelineFlow
from sat_descarga_masiva.domain.model.value_objects import Rfc
from support.installation import build_installation, seed_launch

RFC = "AAA010101AAA"
PERIOD = "2026-11"
#: The month's evidence: the fixture package, stamped with a date inside ``PERIOD``. A package
#: is one month's evidence, so a run for November is seeded with November documents (§7).
EVIDENCE = build_package_bytes(fecha="2026-11-20T10:00:00")


class _Picker:
    """The window's folder dialog, answering the one folder this test prepared."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.asked = 0

    def choose(self, *, purpose: str) -> DirectoryPick:
        self.asked += 1
        return DirectoryPick(state=DirectoryChoice.CHOSEN, path=str(self._path))


def _provider(tmp_path: Path, *, settings: Path, picker: object | None = None):
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        settings_path=settings,
        dialog=picker,  # type: ignore[arg-type]
    )
    assert isinstance(provider, DesktopScreenProvider)
    seed_launch(provider)
    return provider


def _settle(provider: DesktopScreenProvider, *, limit: float = 60.0) -> None:
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:  # pragma: no cover - a hang, not a failure
            raise AssertionError("the run never finished")
        time.sleep(0.01)


def test_one_taxpayer_from_a_chosen_folder_to_a_workbook(tmp_path: Path) -> None:
    # 1. The folder a person prepared: identity and chart only — the evidence is *seeded*.
    datos = tmp_path / "datos"
    build_installation(datos, RFC, evidence=False)
    assert not any((datos / RFC / "source").glob("extracted/**/*.xml"))

    # 2. The folder is chosen with the picker, and the settings file is not inside it.
    settings = tmp_path / "instalacion" / "configuracion.conf"
    picker = _Picker(datos)
    provider = _provider(tmp_path, settings=settings, picker=picker)
    try:
        chosen = provider.perform(ScreenName.CONFIGURE, ScreenAction.CHOOSE)

        assert chosen.accepted is True, chosen.errors
        assert picker.asked == 1
        assert settings.is_file()
        assert not (datos / "configuracion.conf").exists()
        shown = {field.field: field.value for field in provider.query(ScreenName.CONFIGURE).fields}
        assert isinstance(provider.query(ScreenName.CONFIGURE), ConfigurationView)
        assert shown["carpeta_datos"] == "datos", "B5: the name, never the path"

        # Choosing the folder does not choose the taxpayer: the person selects it explicitly.
        assert shown["cliente"] == ""
        provider.settings.save({"cliente": RFC})
        assert provider.settings.values()["cliente"] == RFC
        seed_launch(provider)  # [C] configured the selected taxpayer: [P] only reads the profile

        # 3. Evidence arrives through the approved CLI, not through a private shortcut.
        package = tmp_path / "evidencia.zip"
        package.write_bytes(EVIDENCE)
        artifacts = seed(datos, RFC, package, period=PERIOD)
        assert artifacts >= 1
        assert any((datos / RFC / "source" / "raw").glob("*.zip"))

        # 4. `[P]` runs this taxpayer's evidence.
        view = provider.query(ScreenName.PROCESS)
        assert isinstance(view, ProcessView)
        assert view.available is True, view.detail
        started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=period_of(PERIOD))
        assert started.accepted is True
        _settle(provider)

        report = provider.progress.report
        assert report is not None
        assert (report.accepted, report.status) == (True, "completed"), report.detail
        assert report.documents >= 1
        assert "AAA010101AAA_202611.xlsx" in report.outputs

        # 5. The facts are on disk where the root says they are.
        assert (datos / "output" / "AAA010101AAA_202611.xlsx").is_file() and (
            datos / "sat-descarga.sqlite3"
        ).is_file()
        history = provider.query(ScreenName.HISTORY)
        assert isinstance(history, HistoryView)
        assert [record.run_id for record in history.records] == [f"process-{RFC}-2026-11"]
    finally:
        provider.close()

    # 6. A later launch knows the folder without a seed and without a picker.
    again = _provider(tmp_path, settings=settings)
    try:
        assert again.root == datos
        runs = [run for run in again.runs.for_client(Rfc(RFC)) if run.flow is PipelineFlow.PROCESS]
        assert [run.run_id for run in runs] == [f"process-{RFC}-2026-11"]
    finally:
        again.close()


def period_of(month: str):
    """``YYYY-MM`` as the port's ``Period`` — the page's own shape, not a new vocabulary."""
    from sat_descarga_masiva.application.ports.desktop_screens import Period  # noqa: PLC0415

    year, _, tail = month.partition("-")
    return Period(year=int(year), month=int(tail))
