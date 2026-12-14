"""Batch 1: the window downloads through the *same* chain the CLI uses (§6, §7, DIV-11/12/22).

What this module pins, and why each assertion would have failed before:

- the screen no longer owns the retention chain. It asks **one** ``SatDownloadClient`` for a
  run and hands it the query once; the manifest, the raw store, the extraction and the counts
  all come back from the facade (before: the provider called ``execute``, then rebuilt the
  query and built its own manifest with hardcoded versions);
- the client is built **once per run** (Q-D), by composition, before the slot is claimed — so
  an installation that cannot produce a signing identity is refused with the *reason*
  (``missing_password``, ``certificate_expired``, …) instead of starting a run that could
  never issue a request;
- a classified SAT answer is data; a defect is ``internal_error`` **and** a log record (Q-E);
- a scripted run stamps ``"desconocida"`` for the versions it never read, because a manifest
  must not claim a version the build does not have (§6).

Nothing here touches a socket: the fake facade stands in for the SAT boundary, and the
scripted gateway is used where the point is that the *real* use case reached it.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime
from pathlib import Path

import pytest

from sat_descarga_masiva.application.policies.download import query_for_month
from sat_descarga_masiva.application.ports.desktop_screens import (
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    ScriptedSatGateway,
    build_screen_provider,
)
from sat_descarga_masiva.domain.enums.catalog import Direction
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.model.manifest import build_manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import DownloadOutcome, Package, RequestPackages
from sat_descarga_masiva.domain.model.source import ExtractedXml
from sat_descarga_masiva.domain.model.value_objects import PackageId, RequestId
from sat_descarga_masiva.facade.client import IngestRun
from support.installation import build_installation

RFC = "AAA010101AAA"
_NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))
"""The allowed one-month window against the provider's fixed clock."""

REQUEST_ID = RequestId("4e80345d-917f-40bb-a98f-4a73939353c5")

_WORKDIR: list[Path] = []


@pytest.fixture(autouse=True)
def _hermetic_workdir(tmp_path: Path) -> None:
    """Every provider built here writes into this test's ``tmp_path``, never into ``/tmp``."""
    _WORKDIR[:] = [tmp_path / "source"]


def _installation(*, evidence: bool = True) -> Path:
    return build_installation(_WORKDIR[0].parent, rfc=RFC, evidence=evidence)


def _settle(provider: DesktopScreenProvider, *, limit: float = 5.0) -> None:
    """Wait for the background operation, failing instead of hanging."""
    deadline = time.monotonic() + limit
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:
            pytest.fail("the download operation never finished")
        time.sleep(0.005)


def _run(query: DownloadQuery, *, packages: int, xmls: int) -> IngestRun:
    """What the facade answers for one unit: the outcome plus what it retained."""
    downloaded = tuple(
        Package(PackageId(f"paquete-{index}"), b"contenido") for index in range(packages)
    )
    outcome = DownloadOutcome(
        request_id=REQUEST_ID,
        state=RequestState.COMPLETED,
        classification=ErrorClassification.OK,
        batches=(RequestPackages(REQUEST_ID, downloaded),) if downloaded else (),
    )
    artifacts = tuple(
        build_manifest(
            sha256=f"{index:064d}",
            client_rfc=query.rfc_solicitante,
            service=query.service,
            direction=query.direction,
            request_id=REQUEST_ID,
            package_id=PackageId(f"paquete-{index}"),
            downloaded_at=datetime(2026, 11, 28, 10, 24),
            satcfdi_version="desktop-test",
            application_version="desktop-test",
            query=query,
            policy_version=1,
        )
        for index in range(packages)
    )
    extracted = tuple(
        ExtractedXml(uuid=f"uuid-{index}", tipo="cfdi", sha256=f"{index:064d}")
        for index in range(xmls)
    )
    return IngestRun(outcome=outcome, artifacts=artifacts, extracted=extracted)


class _Facade:
    """A ``SatDownloadClient`` as the provider sees it: one method, and what it was asked."""

    def __init__(
        self,
        *,
        packages: int = 2,
        xmls: int = 3,
        failure: BaseException | None = None,
    ) -> None:
        self.queries: list[DownloadQuery] = []
        self._packages = packages
        self._xmls = xmls
        self._failure = failure

    def download_and_ingest_run(self, query: DownloadQuery) -> IngestRun:
        self.queries.append(query)
        if self._failure is not None:
            raise self._failure
        return _run(query, packages=self._packages, xmls=self._xmls)


class _Factory:
    """Records how composition was asked for a client, and answers with one facade."""

    def __init__(
        self, facade: _Facade | None = None, *, failure: BaseException | None = None
    ) -> None:
        self.calls: list[tuple[str, Path, object]] = []
        self._facade = facade if facade is not None else _Facade()
        self._failure = failure

    def __call__(self, *, context: object, root: Path, progress: object) -> _Facade:
        self.calls.append((context.rfc.value, root, progress))  # type: ignore[attr-defined]
        if self._failure is not None:
            raise self._failure
        return self._facade


def _provider(**kwargs: object) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=_WORKDIR[0], data_root=_installation(), selected_client=RFC, **kwargs
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


# --- the facade owns the chain ----------------------------------------------


def test_one_run_builds_one_client_and_issues_one_query_per_unit() -> None:
    """One session per run (Q-D), and each unit's query is built once, not rebuilt (§6)."""
    factory = _Factory()
    provider = _provider(client_factory=factory)

    assert (
        provider.perform(
            ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1]
        ).accepted
        is True
    )
    _settle(provider)

    assert len(factory.calls) == 1, "one client per run, not one per unit"
    assert len(factory._facade.queries) == 2, "one query per month/direction unit"
    assert [query.direction for query in factory._facade.queries] == [
        Direction.EMITIDOS,
        Direction.RECIBIDOS,
    ]


def test_the_factory_receives_the_taxpayer_the_root_and_the_progress_channel() -> None:
    factory = _Factory()
    provider = _provider(client_factory=factory)

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    rfc, root, progress = factory.calls[0]
    assert rfc == RFC
    assert root == _WORKDIR[0].parent, "the installation the run acts on"
    assert progress is provider.progress, "the window must poll the channel the run writes"


def test_the_report_counts_what_the_facade_retained() -> None:
    """``packages`` comes from the facade's own result, never from a re-count."""
    factory = _Factory(_Facade(packages=2, xmls=3))
    provider = _provider(client_factory=factory)

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.accepted is True
    assert report.packages == 4, "two directions, two packages each"
    assert report.xmls == 6, "two directions, three XMLs each"
    assert report.documents == 0, "a download reports packages/XMLs, not documents"
    assert report.detail == ErrorClassification.OK.value


def test_the_query_the_facade_ran_is_the_one_the_screen_built() -> None:
    """§7: the request that produced a package is the request the manifest will name."""
    factory = _Factory()
    provider = _provider(client_factory=factory)

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    emitidos, recibidos = factory._facade.queries
    assert (emitidos.direction, recibidos.direction) == (Direction.EMITIDOS, Direction.RECIBIDOS)
    assert emitidos.rfc_solicitante.value == RFC
    assert (emitidos.date_range.start.year, emitidos.date_range.start.month) == (2026, 11)
    assert emitidos.date_range.start.day == 1
    assert (emitidos.date_range.end.day, emitidos.date_range.end.second) == (30, 59)
    assert emitidos == query_for_month(year=2026, month=11, direction=Direction.EMITIDOS, rfc=RFC)


# --- readiness refuses before the slot --------------------------------------


def test_a_setup_failure_refuses_before_the_slot_and_never_queries() -> None:
    """§7: no FIEL password is a named refusal, not a run that claims the window."""
    factory = _Factory(
        failure=SetupError("falta la contraseña", problem=SetupProblem.MISSING_PASSWORD)
    )
    provider = _provider(client_factory=factory)

    outcome = provider.perform(
        ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1]
    )
    _settle(provider)

    assert outcome.accepted is False
    assert outcome.detail == SetupProblem.MISSING_PASSWORD.value
    assert provider.progress.report is None, "no operation was claimed, so there is no report"
    assert factory._facade.queries == []


def test_a_readiness_refusal_is_not_logged_as_a_defect(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing password is a fact about the installation, not a traceback (Q-E)."""
    caplog.set_level(logging.DEBUG, logger="sat_descarga_masiva.composition.providers.desktop")
    factory = _Factory(failure=SetupError("vencido", problem=SetupProblem.CERTIFICATE_EXPIRED))
    provider = _provider(client_factory=factory)

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    assert caplog.records == []


# --- a defect is a defect ----------------------------------------------------


def test_an_unexpected_failure_is_an_internal_error_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Q-E: an unexpected exception is recorded, and reported as ``internal_error``."""
    caplog.set_level(logging.ERROR, logger="sat_descarga_masiva.composition.providers.desktop")
    factory = _Factory(_Facade(failure=RuntimeError("el hilo se cayó")))
    provider = _provider(client_factory=factory)

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    report = provider.progress.report
    assert report is not None
    assert report.accepted is False
    assert report.detail == "internal_error"
    assert "RuntimeError" in caplog.text, "the type is the diagnostic context a log needs"
    assert RFC in caplog.text


# --- the scripted path leaves through the same door -------------------------


def test_a_scripted_run_leaves_through_the_facade_and_invents_no_version() -> None:
    """A scripted manifest must not claim a version this build never read (§6)."""
    gateway = ScriptedSatGateway((RequestState.COMPLETED, "5000", ("P1", "P2")))
    provider = build_screen_provider(
        workdir=_WORKDIR[0],
        data_root=_installation(evidence=False),
        gateway=gateway,
        selected_client=RFC,
    )

    provider.perform(ScreenName.DOWNLOAD, ScreenAction.RUN, desde=_NOVEMBER[0], hasta=_NOVEMBER[1])
    _settle(provider)

    report = provider.progress.report
    assert report is not None and report.packages == 2
    assert [package.value for package in gateway.downloaded] == ["P1", "P2"]

    sidecars = sorted((_WORKDIR[0].parent / RFC / "source" / "raw").glob("*.manifest.json"))
    assert len(sidecars) == 1, "the facade stored the package's §6 manifest"

    payload = sidecars[0].read_text(encoding="utf-8")
    assert '"satcfdi_version": "desconocida"' in payload
    assert '"application_version": "desconocida"' in payload
    assert '"direction": "emitidos"' in payload
