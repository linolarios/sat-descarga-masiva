"""P0 regression: ``[C]`` opens even when a prerequisite cannot be checked.

The shipped defect: selecting **Configuración** showed ``ERROR AL PROCESAR``. Tracing it
server-side found that ``_configuration_view`` now renders *readiness*, one of whose probes
opens the installation's storage (``<root>/mappings/<RFC>.yaml`` through the store). When
that raised — a locked database, an unreadable installation — the exception escaped the
view, ``bridge.screen_query`` caught it as a generic fault and answered ``OPERATION_FAILED``,
and the page drew its generic sentence instead of the screen.

Configuration is the product's first screen: it must open on a fresh, broken or half
installed machine, with each missing prerequisite *displayed*, never a refusal to open.
"""

from __future__ import annotations

import logging
import sqlite3
import tempfile
from pathlib import Path

from sat_descarga_masiva.application.ports.desktop_screens import ScreenName
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.desktop.bridge import DesktopBridge
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider

RFC = "AAA010101AAA"


def _provider(tmp_path: Path) -> DesktopScreenProvider:
    (tmp_path / "datos" / RFC / "identidad").mkdir(parents=True)
    provider = build_screen_provider(
        workdir=tmp_path / "work",
        data_root=tmp_path / "datos",
        settings_path=tmp_path / "configuracion.conf",
        selected_client=RFC,
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def test_the_configuration_screen_opens_when_the_store_cannot_be_opened(
    tmp_path: Path, caplog: logging.LogCaptureFixture
) -> None:
    """A broken storage is *one unsatisfied prerequisite*, not a screen that refuses to open."""
    caplog.set_level(logging.WARNING, logger="sat_descarga_masiva.composition.providers.desktop")
    provider = _provider(tmp_path)

    def boom() -> object:
        raise sqlite3.OperationalError("database is locked")

    provider._store = boom  # type: ignore[method-assign]
    try:
        view = provider.query(ScreenName.CONFIGURE)
    finally:
        provider.close()

    catalogo = next(item for item in view.readiness if item.item == "catalogo")
    assert catalogo.ready is False
    assert catalogo.detail == "mapping_unavailable"
    assert [item.item for item in view.readiness] == [
        "contribuyente",
        "fiel",
        "csf",
        "regimen",
        "catalogo",
    ]
    # The fault is recorded by type — diagnosable, and never a path, a password or a document.
    assert "OperationalError" in caplog.text
    assert str(tmp_path) not in caplog.text


def test_the_bridge_answers_the_configuration_screen_instead_of_a_generic_failure(
    tmp_path: Path,
) -> None:
    """The exact wire call the page makes: ``screen_query`` for ``configure`` must succeed."""
    provider = _provider(tmp_path)

    def boom() -> object:
        raise sqlite3.OperationalError("database is locked")

    provider._store = boom  # type: ignore[method-assign]
    bridge = DesktopBridge(DemoAppStateProvider(), screens=provider, progress=provider.progress)
    try:
        answer = bridge.handle("screen_query", "r1", {"screen": "configure"})
    finally:
        provider.close()

    assert answer["ok"] is True, answer
    payload = answer["result"]
    assert payload["screen"] == "configure"
    assert [item["item"] for item in payload["readiness"]] == [
        "contribuyente",
        "fiel",
        "csf",
        "regimen",
        "catalogo",
    ]
    assert payload["readiness"][-1]["ready"] is False


def test_the_configuration_screen_opens_before_any_taxpayer_is_configured(
    tmp_path: Path,
) -> None:
    """A fresh installation: no folders, no profile, and still a screen to configure in."""
    empty = Path(tempfile.mkdtemp(dir=tmp_path))
    provider = build_screen_provider(
        workdir=tmp_path / "work2", data_root=empty, settings_path=tmp_path / "c2.conf"
    )
    assert isinstance(provider, DesktopScreenProvider)
    try:
        view = provider.query(ScreenName.CONFIGURE)
    finally:
        provider.close()

    assert [item.item for item in view.readiness] == [
        "contribuyente",
        "fiel",
        "csf",
        "regimen",
        "catalogo",
    ]
    assert all(item.ready is False for item in view.readiness)
