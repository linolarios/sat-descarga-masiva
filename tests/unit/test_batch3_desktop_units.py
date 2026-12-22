"""Batch 3: the desktop walk of month × direction, through the one facade chain.

The window must execute every selected month in ascending order, ``EMITIDOS`` before
``RECIBIDOS``, build each unit's query exactly once, and report every unit's own facts.
A classified non-clean answer is data and the loop continues; an operational exception
stops it, keeps what earlier units retained, and marks the rest ``not_attempted``.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime
from pathlib import Path

import pytest

from sat_descarga_masiva.application.policies.download import query_for_month
from sat_descarga_masiva.application.ports.desktop_progress import OperationReport
from sat_descarga_masiva.application.ports.desktop_screens import ScreenAction, ScreenName
from sat_descarga_masiva.application.ports.progress import Activity
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    OperationState,
    build_screen_provider,
)
from sat_descarga_masiva.domain.enums.catalog import Direction
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.errors import (
    SatRequestFailedError,
    SourceIntegrityError,
    UnexpectedSatResponseError,
)
from sat_descarga_masiva.domain.model.manifest import build_manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import (
    DownloadOutcome,
    Package,
    RequestPackages,
)
from sat_descarga_masiva.domain.model.source import ExtractedXml, sha256_hex
from sat_descarga_masiva.domain.model.value_objects import PackageId, RequestId
from sat_descarga_masiva.facade.client import IngestRun
from sat_descarga_masiva.infrastructure.client_layout import client_paths
from sat_descarga_masiva.infrastructure.source.filesystem_sink import FilesystemSourceArtifactSink
from support.installation import build_installation

RFC = "AAA010101AAA"
REQUEST_ID = RequestId("4e80345d-917f-40bb-a98f-4a73939353c5")
WINDOW = (date(2025, 1, 15), date(2025, 3, 10))
"""January through March 2025: historical, so the provider's clock always allows it."""

EXPECTED_ORDER = (
    ("2025-01", Direction.EMITIDOS),
    ("2025-01", Direction.RECIBIDOS),
    ("2025-02", Direction.EMITIDOS),
    ("2025-02", Direction.RECIBIDOS),
    ("2025-03", Direction.EMITIDOS),
    ("2025-03", Direction.RECIBIDOS),
)


def _run(
    query: DownloadQuery,
    *,
    packages: int = 1,
    xmls: int = 1,
    classification: ErrorClassification = ErrorClassification.OK,
) -> IngestRun:
    """What the facade answers for one unit, with a manifest built from *that* query."""
    downloaded = tuple(
        Package(PackageId(f"pkg-{index}"), b"contenido") for index in range(packages)
    )
    outcome = DownloadOutcome(
        request_id=REQUEST_ID,
        state=RequestState.COMPLETED,
        classification=classification,
        batches=(RequestPackages(REQUEST_ID, downloaded),) if downloaded else (),
    )
    artifacts = tuple(
        build_manifest(
            sha256=f"{index:064d}",
            client_rfc=query.rfc_solicitante,
            service=query.service,
            direction=query.direction,
            request_id=REQUEST_ID,
            package_id=PackageId(f"pkg-{index}"),
            downloaded_at=datetime(2025, 1, 1),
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
    """A ``SatDownloadClient`` as the provider sees it, with a per-unit behaviour."""

    def __init__(self, behaviour: object = None) -> None:
        self.queries: list[DownloadQuery] = []
        self.manifests: list[object] = []
        self.snapshots: list[object] = []
        self.state: object | None = None
        self._behaviour = behaviour or (lambda query, index: _run(query))

    def download_and_ingest_run(self, query: DownloadQuery) -> IngestRun:
        self.queries.append(query)
        if self.state is not None:
            self.snapshots.append(self.state.snapshot())  # type: ignore[attr-defined]
        answer = self._behaviour(query, len(self.queries))  # type: ignore[operator]
        if isinstance(answer, BaseException):
            raise answer
        self.manifests.extend(answer.artifacts)
        return answer


class _Factory:
    def __init__(self, facade: _Facade) -> None:
        self.calls: list[str] = []
        self._facade = facade

    def __call__(self, *, context: object, root: Path, progress: object) -> _Facade:
        self.calls.append(context.rfc.value)  # type: ignore[attr-defined]
        return self._facade


def _provider(tmp_path: Path, facade: _Facade) -> tuple[DesktopScreenProvider, _Factory]:
    root = build_installation(tmp_path / "datos")
    factory = _Factory(facade)
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=root,
        client_factory=factory,
        selected_client=RFC,
    )
    assert isinstance(provider, DesktopScreenProvider)
    facade.state = provider.progress
    return provider, factory


def _settle(provider: DesktopScreenProvider) -> None:
    end = time.monotonic() + 5.0
    while provider.progress.snapshot().running:
        if time.monotonic() > end:
            pytest.fail("the download operation never finished")
        time.sleep(0.005)


def _download(provider: DesktopScreenProvider, window: tuple[date, date] = WINDOW) -> None:
    started = provider.perform(
        ScreenName.DOWNLOAD, ScreenAction.RUN, desde=window[0], hasta=window[1]
    )
    assert started.accepted is True
    _settle(provider)


# --- ordering and query identity --------------------------------------------


def test_three_months_execute_emitidos_then_recibidos_in_ascending_order(tmp_path: Path) -> None:
    facade = _Facade()
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    seen = tuple(
        (query.date_range.start.strftime("%Y-%m"), query.direction) for query in facade.queries
    )
    assert seen == EXPECTED_ORDER


def test_the_query_is_built_exactly_once_per_unit(tmp_path: Path) -> None:
    facade = _Facade()
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    assert len(facade.queries) == 6
    assert len({id(query) for query in facade.queries}) == 6
    for (label, direction), query in zip(EXPECTED_ORDER, facade.queries, strict=True):
        year, month = (int(part) for part in label.split("-"))
        assert query == query_for_month(year=year, month=month, direction=direction, rfc=RFC)


def test_the_manifest_is_stamped_from_the_query_the_executor_ran(tmp_path: Path) -> None:
    facade = _Facade()
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    assert [manifest.direction for manifest in facade.manifests] == [  # type: ignore[attr-defined]
        query.direction for query in facade.queries
    ]


def test_one_run_builds_one_client_not_one_per_unit(tmp_path: Path) -> None:
    facade = _Facade()
    provider, factory = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    assert factory.calls == [RFC], "one FIEL read and one session for the whole run"


def test_a_one_month_run_is_emitidos_then_recibidos(tmp_path: Path) -> None:
    facade = _Facade()
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider, (date(2025, 5, 1), date(2025, 5, 31)))
    finally:
        provider.close()

    assert [query.direction for query in facade.queries] == [
        Direction.EMITIDOS,
        Direction.RECIBIDOS,
    ]


# --- progress ----------------------------------------------------------------


def test_progress_identifies_each_unit_and_is_ordered(tmp_path: Path) -> None:
    facade = _Facade()
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    seen = [(snap.period, snap.direction) for snap in facade.snapshots]  # type: ignore[attr-defined]
    assert seen == [(label, direction.value) for label, direction in EXPECTED_ORDER]
    sequences = [snap.sequence for snap in facade.snapshots]  # type: ignore[attr-defined]
    assert sequences == sorted(sequences) and len(set(sequences)) == len(sequences)


def test_the_operation_state_names_period_direction_and_phase() -> None:
    state = OperationState()
    assert state.begin(ScreenName.DOWNLOAD.value) is True
    state.begin_unit("2025-01", "emitidos")
    state.waiting(Activity.DOWNLOADING_PACKAGES)

    snapshot = state.snapshot()
    assert (snapshot.period, snapshot.direction, snapshot.phase) == (
        "2025-01",
        "emitidos",
        "downloading-packages",
    )

    before = snapshot.sequence
    state.waiting(Activity.INGESTING)
    later = state.snapshot()
    assert later.phase == "ingesting"
    assert later.sequence > before, "progress only ever moves forward"


def test_the_operation_state_reports_the_seconds_a_unit_has_waited() -> None:
    now = [100.0]
    state = OperationState(monotonic=lambda: now[0])
    assert state.snapshot().waited_seconds is None

    assert state.begin(ScreenName.DOWNLOAD.value) is True
    assert state.snapshot().waited_seconds is None, "no unit is in flight yet"

    state.begin_unit("2025-01", "emitidos")
    now[0] = 850.9
    assert state.snapshot().waited_seconds == 750

    state.begin_unit("2025-01", "recibidos")
    assert state.snapshot().waited_seconds == 0, "each unit starts its own clock"

    state.finish(OperationReport(operation="download", accepted=True, finished=True))
    assert state.snapshot().waited_seconds is None


# --- continuation and classified outcomes ----------------------------------


def test_a_classified_non_clean_outcome_is_data_and_the_loop_continues(tmp_path: Path) -> None:
    def behaviour(query: DownloadQuery, index: int) -> IngestRun:
        if index == 1:
            return _run(query, packages=0, xmls=0, classification=ErrorClassification.QUOTA_WAIT)
        return _run(query)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.accepted is True, "a classified answer is not an operational failure"
    assert report.units[0].status == "failed"
    assert report.units[0].detail == "quota_wait"
    assert len(facade.queries) == 6, "the loop continued past the classified unit"
    assert report.detail == "incomplete"


def test_an_operational_failure_stops_and_marks_the_rest_not_attempted(tmp_path: Path) -> None:
    def behaviour(query: DownloadQuery, index: int) -> IngestRun:
        if index == 4:
            raise SatRequestFailedError(
                "terminal", estado_solicitud=5, cod_estatus="5005", mensaje="rechazada"
            )
        return _run(query)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.accepted is False
    assert report.detail == "sat_request_failed"
    assert [unit.status for unit in report.units] == [
        "ok",
        "ok",
        "ok",
        "failed",
        "not_attempted",
        "not_attempted",
    ]
    failed = report.units[3]
    assert (failed.code, failed.message, failed.request_state) == ("5005", "rechazada", "5")
    assert report.packages == 3, "earlier successful units are preserved"
    assert len(facade.queries) == 4, "nothing after the failure was attempted"


def test_an_unexpected_exception_is_internal_error_and_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR, logger="sat_descarga_masiva.composition.providers.desktop")

    def behaviour(query: DownloadQuery, index: int) -> IngestRun:
        if index == 2:
            raise RuntimeError("boom")
        return _run(query)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.detail == "internal_error"
    assert report.units[1].error == "internal_error"
    assert report.units[1].detail == "RuntimeError"
    assert report.packages == 1
    assert "RuntimeError" in caplog.text and RFC in caplog.text


def test_an_ingestion_failure_is_visible_and_does_not_falsify_counts(tmp_path: Path) -> None:
    def behaviour(query: DownloadQuery, index: int) -> IngestRun:
        if index == 2:
            raise SourceIntegrityError("hash mismatch")
        return _run(query, packages=2, xmls=3)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.accepted is False
    assert report.detail == "ingestion_error"
    assert (report.units[0].status, report.units[0].packages, report.units[0].xmls) == (
        "ok",
        2,
        3,
    )
    assert report.units[1].error == "ingestion_error"
    assert (report.packages, report.xmls) == (2, 3), "the earlier unit's counts survive"
    assert report.units[2].status == "not_attempted"


def test_an_empty_period_is_empty_not_a_failure_and_does_not_stop(tmp_path: Path) -> None:
    def behaviour(query: DownloadQuery, index: int) -> IngestRun:
        if index == 1:
            return _run(query, packages=0, xmls=0, classification=ErrorClassification.NOT_FOUND)
        return _run(query)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.units[0].status == "empty"
    assert (report.units[0].packages, report.units[0].xmls) == (0, 0)
    assert len(facade.queries) == 6, "an empty unit does not stop the run"
    assert report.accepted is True


def test_all_empty_is_a_completed_empty_result(tmp_path: Path) -> None:
    facade = _Facade(
        lambda query, index: _run(
            query, packages=0, xmls=0, classification=ErrorClassification.NOT_FOUND
        )
    )
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.detail == "not_found"
    assert all(unit.status == "empty" for unit in report.units)
    assert (report.packages, report.xmls) == (0, 0)


# --- SAT repeat limits and periods already on disk -------------------------


def test_a_repeat_limit_answer_keeps_its_sat_code_and_the_run_goes_on(tmp_path: Path) -> None:
    def behaviour(query: DownloadQuery, index: int) -> object:
        if index == 2:
            return UnexpectedSatResponseError(
                "SAT request returned no request id", cod_estatus="5005", mensaje="duplicada"
            )
        return _run(query)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.accepted is True, "SAT's refusal to repeat is an answer, not a run fault"
    assert len(facade.queries) == 6, "the units after the refused one were still requested"
    refused = report.units[1]
    assert refused.status == "failed"
    assert (refused.code, refused.message) == ("5005", "duplicada")
    assert refused.detail == "sat_duplicate_request"
    assert refused.error is None
    assert report.detail == "incomplete"


def test_the_lifetime_limit_has_its_own_reason(tmp_path: Path) -> None:
    def behaviour(query: DownloadQuery, index: int) -> object:
        if index == 1:
            return UnexpectedSatResponseError(
                "SAT request returned no request id", cod_estatus="5002", mensaje="agotadas"
            )
        return _run(query)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.units[0].detail == "sat_lifetime_limit"
    assert report.units[0].code == "5002"


def test_any_other_unexpected_answer_stops_the_run_but_keeps_what_sat_said(
    tmp_path: Path,
) -> None:
    def behaviour(query: DownloadQuery, index: int) -> object:
        if index == 2:
            return UnexpectedSatResponseError(
                "SAT request returned no request id", cod_estatus="300", mensaje="usuario"
            )
        return _run(query)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.accepted is False
    assert report.detail == "unexpected_sat_response"
    assert (report.units[1].code, report.units[1].message) == ("300", "usuario")
    assert [unit.status for unit in report.units[2:]] == ["not_attempted"] * 4
    assert len(facade.queries) == 2


def test_a_period_already_retained_is_not_requested_again(tmp_path: Path) -> None:
    facade = _Facade()
    provider, _ = _provider(tmp_path, facade)
    sink = FilesystemSourceArtifactSink(client_paths(tmp_path / "datos", RFC).source)
    query = query_for_month(year=2025, month=1, direction=Direction.RECIBIDOS, rfc=RFC)
    content = b"paquete ya descargado"
    sink.store(
        build_manifest(
            sha256=sha256_hex(content),
            client_rfc=query.rfc_solicitante,
            service=query.service,
            direction=query.direction,
            request_id=REQUEST_ID,
            package_id=PackageId("antes"),
            downloaded_at=datetime(2025, 1, 1),
            satcfdi_version="desktop-test",
            application_version="desktop-test",
            query=query,
            policy_version=1,
        ),
        content,
    )
    try:
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert report.accepted is True
    assert query not in facade.queries, "nothing was sent for the retained period"
    assert len(facade.queries) == 5
    assert report.units[1].status == "already_downloaded"
    assert [unit.status for unit in report.units].count("ok") == 5


def test_a_completed_month_is_recorded_so_the_next_run_skips_it(tmp_path: Path) -> None:
    raw = client_paths(tmp_path / "datos", RFC).source / "raw"

    def behaviour(query: DownloadQuery, index: int) -> IngestRun:
        # Retained evidence, as a split month leaves it: packages on disk, but no single
        # manifest that records the whole month's query.
        raw.mkdir(parents=True, exist_ok=True)
        (raw / f"{0:064d}.zip").write_bytes(b"contenido")
        return _run(query)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
        assert len(facade.queries) == 6
        _download(provider)
    finally:
        provider.close()

    report = provider.progress.report
    assert report is not None
    assert len(facade.queries) == 6, "the second run sent nothing to SAT"
    assert [unit.status for unit in report.units] == ["already_downloaded"] * 6


def test_an_empty_or_failed_month_is_not_recorded(tmp_path: Path) -> None:
    def behaviour(query: DownloadQuery, index: int) -> IngestRun:
        return _run(query, packages=0, xmls=0, classification=ErrorClassification.NOT_FOUND)

    facade = _Facade(behaviour)
    provider, _ = _provider(tmp_path, facade)
    try:
        _download(provider)
        _download(provider)
    finally:
        provider.close()

    assert len(facade.queries) == 12, "a month with nothing in it is asked again"
