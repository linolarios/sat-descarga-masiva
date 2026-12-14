"""Readiness is per operation: the chart of accounts gates Process, never save or download.

Manual testing showed ``GUARDAR CONFIGURACIÓN`` ending in ``CONFIGURACIÓN INCOMPLETA`` for a
taxpayer with a valid FIEL and no chart of accounts. The contract these tests pin:

- *download* needs the selected taxpayer and a valid FIEL, nothing else;
- *process* additionally needs the constancia, the profile and a chart, and says which.

Everything is synthetic; the FIEL's validity is the injected probe's answer.
"""

from __future__ import annotations

import time
from datetime import date
from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationView,
    DownloadView,
    ProcessView,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.facade.client import IngestRun
from support.installation import build_installation

RFC = "AAA010101AAA"
_NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))


class _Facade:
    """A download client that records what it was asked and retains nothing."""

    def __init__(self) -> None:
        self.queries: list[object] = []

    def download_and_ingest_run(self, query: object) -> IngestRun:
        self.queries.append(query)
        raise AssertionError("the readiness tests never need a real unit result")


class _Factory:
    """Production's seam: a valid FIEL answers with a client, an invalid one is refused."""

    def __init__(self, *, valid: bool) -> None:
        self.valid = valid
        self.facade = _Facade()

    def __call__(self, *, context: object, root: Path, progress: object) -> _Facade:  # noqa: ARG002
        if not self.valid:
            raise SetupError("certificado vencido", problem=SetupProblem.CERTIFICATE_EXPIRED)
        return self.facade


def _provider(
    tmp_path: Path, *, valid_fiel: bool, chart: bool
) -> tuple[DesktopScreenProvider, _Factory]:
    build_installation(tmp_path / "datos", RFC, chart=chart, evidence=True)
    factory = _Factory(valid=valid_fiel)
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=tmp_path / "datos",
        settings_path=tmp_path / "instalacion" / "configuracion.conf",
        db_path=tmp_path / "sat.sqlite3",
        client_factory=factory,
        credentials_probe=lambda _root, _client: valid_fiel,
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider, factory


def _save(provider: DesktopScreenProvider):  # noqa: ANN202 - a port dataclass
    return provider.perform(
        ScreenName.CONFIGURE,
        ScreenAction.SAVE,
        values={"cliente": RFC, "carpeta_descargas": "descargas"},
    )


def _readiness(view: object) -> dict[str, tuple[bool, str | None]]:
    assert isinstance(view, ConfigurationView)
    return {item.item: (item.ready, item.detail) for item in view.readiness}


def _wait(provider: DesktopScreenProvider) -> None:
    deadline = time.monotonic() + 5
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the operation never finished")
        time.sleep(0.005)


def test_valid_fiel_without_a_chart_saves_the_configuration(tmp_path: Path) -> None:
    provider, _ = _provider(tmp_path, valid_fiel=True, chart=False)
    try:
        outcome = _save(provider)

        assert outcome.accepted is True, outcome.detail
        readiness = _readiness(provider.query(ScreenName.CONFIGURE))
        assert readiness["contribuyente"] == (True, None)
        assert readiness["fiel"] == (True, None)
        # The chart is reported for what it is — missing — without failing the save.
        assert readiness["catalogo"] == (False, "mapping_unavailable")
    finally:
        provider.close()


def test_valid_fiel_without_a_chart_may_download(tmp_path: Path) -> None:
    provider, factory = _provider(tmp_path, valid_fiel=True, chart=False)
    try:
        assert _save(provider).accepted is True
        view = provider.query(ScreenName.DOWNLOAD)
        assert isinstance(view, DownloadView)
        assert view.available is True, "downloading never consults the chart"

        outcome = provider.perform(
            ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1]
        )
        _wait(provider)

        assert outcome.accepted is True, outcome.detail
        assert factory.facade.queries, "the download reached the SAT client without a chart"
    finally:
        provider.close()


def test_valid_fiel_without_a_chart_refuses_process_naming_the_chart(tmp_path: Path) -> None:
    provider, _ = _provider(tmp_path, valid_fiel=True, chart=False)
    try:
        assert _save(provider).accepted is True
        view = provider.query(ScreenName.PROCESS)
        assert isinstance(view, ProcessView)
        assert view.available is False
        assert view.detail == "mapping_unavailable"
        assert "mapping_unavailable" in view.blockers

        outcome = provider.perform(
            ScreenName.PROCESS, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1]
        )

        assert outcome.accepted is False
        assert outcome.detail == "mapping_unavailable"
        assert provider.progress.report is None, "nothing was claimed or invented"
    finally:
        provider.close()


def test_valid_fiel_and_a_valid_chart_are_ready_for_both(tmp_path: Path) -> None:
    provider, _ = _provider(tmp_path, valid_fiel=True, chart=True)
    try:
        assert _save(provider).accepted is True
        download = provider.query(ScreenName.DOWNLOAD)
        process = provider.query(ScreenName.PROCESS)
        assert isinstance(download, DownloadView)
        assert isinstance(process, ProcessView)
        assert download.available is True
        assert process.available is True, process.blockers
        readiness = _readiness(provider.query(ScreenName.CONFIGURE))
        assert readiness["fiel"][0] is True
        assert readiness["catalogo"] == (True, None)
    finally:
        provider.close()


@pytest.mark.parametrize("chart", [True, False])
def test_an_invalid_fiel_blocks_download_whatever_the_chart_says(
    tmp_path: Path, *, chart: bool
) -> None:
    provider, factory = _provider(tmp_path, valid_fiel=False, chart=chart)
    try:
        assert _save(provider).accepted is True, "saving is not gated on the credential"
        assert _readiness(provider.query(ScreenName.CONFIGURE))["fiel"][0] is False

        outcome = provider.perform(
            ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1]
        )

        assert outcome.accepted is False
        assert outcome.detail == SetupProblem.CERTIFICATE_EXPIRED.value
        assert provider.progress.report is None
        assert factory.facade.queries == []
    finally:
        provider.close()
