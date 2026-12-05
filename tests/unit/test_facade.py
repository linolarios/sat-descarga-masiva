"""M1: SatDownloadClient facade — download + ingest orchestration (§4 #9)."""

from datetime import UTC, datetime

import pytest

from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.model.manifest import Manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import DownloadOutcome, Package, RequestPackages
from sat_descarga_masiva.domain.model.source import ExtractedXml, sha256_hex
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc
from sat_descarga_masiva.facade.client import SatDownloadClient, VersionInfo

RFC = Rfc("AAA010101AAA")
RID = RequestId("4e80345d-917f-40bb-a98f-4a73939353c5")
VERSIONS = VersionInfo(satcfdi_version="26.8.0", application_version="0.1.0")
NOW = datetime(2026, 1, 31, 12, tzinfo=UTC)
POLICY_VERSION = 7


def _query() -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, 1, 1), datetime(2026, 1, 31)),
        rfc_solicitante=RFC,
        document_status=DocumentStatus.VIGENTE,
    )


class FakeClock:
    def now(self) -> datetime:
        return NOW


class FakeExecutor:
    def __init__(self, outcome: DownloadOutcome) -> None:
        self._outcome = outcome
        self.queries: list[DownloadQuery] = []

    def execute(self, query: DownloadQuery) -> DownloadOutcome:
        self.queries.append(query)
        return self._outcome


class FakeIngester:
    def __init__(self, result: tuple[ExtractedXml, ...] = ()) -> None:
        self._result = result
        self.calls: list[tuple[Package, Manifest]] = []

    def ingest(self, package: Package, manifest: Manifest) -> tuple[ExtractedXml, ...]:
        self.calls.append((package, manifest))
        return self._result


def _client(executor: FakeExecutor, ingester: FakeIngester) -> SatDownloadClient:
    return SatDownloadClient(
        executor=executor,
        ingester=ingester,
        clock=FakeClock(),
        versions=VERSIONS,
        policy_version=POLICY_VERSION,
    )


def test_one_package_chains_download_to_ingest() -> None:
    content = b"PKzip"
    package = Package(PackageId(f"{RID}_01"), content)
    extracted = (ExtractedXml("u1", "ingreso", sha256_hex(b"<x/>")),)
    executor = FakeExecutor(
        DownloadOutcome(
            request_id=RID,
            state=RequestState.COMPLETED,
            classification=ErrorClassification.OK,
            batches=(RequestPackages(RID, (package,)),),
        )
    )
    ingester = FakeIngester(result=extracted)

    result = _client(executor, ingester).download_and_ingest(_query())

    assert executor.queries == [_query()]
    assert len(ingester.calls) == 1
    called_package, manifest = ingester.calls[0]
    assert called_package is package
    assert manifest.request_id == RID
    assert manifest.query == _query()
    assert manifest.package_id == package.package_id
    assert manifest.sha256 == sha256_hex(content)  # ZIP bytes, not extracted XML
    assert manifest.downloaded_at == NOW
    assert manifest.satcfdi_version == "26.8.0"
    assert manifest.application_version == "0.1.0"
    assert manifest.policy_version == POLICY_VERSION
    assert result == extracted


def test_multiple_packages_each_get_own_manifest_in_order() -> None:
    p1 = Package(PackageId(f"{RID}_01"), b"zip1")
    p2 = Package(PackageId(f"{RID}_02"), b"zip2")
    executor = FakeExecutor(
        DownloadOutcome(
            request_id=RID,
            state=RequestState.COMPLETED,
            classification=ErrorClassification.OK,
            batches=(RequestPackages(RID, (p1, p2)),),
        )
    )
    ingester = FakeIngester(result=(ExtractedXml("u1", "ingreso", "h"),))

    _client(executor, ingester).download_and_ingest(_query())

    assert len(ingester.calls) == 2
    for i, (called_package, manifest) in enumerate(ingester.calls):
        expected = p1 if i == 0 else p2
        assert called_package is expected
        assert manifest.request_id == RID  # same request_id on every manifest
        assert manifest.package_id == expected.package_id
        assert manifest.sha256 == sha256_hex(expected.content)


def test_zero_packages_is_noop() -> None:
    executor = FakeExecutor(
        DownloadOutcome(
            request_id=RID,
            state=RequestState.COMPLETED,
            classification=ErrorClassification.OK,
            batches=(),
        )
    )
    ingester = FakeIngester()

    result = _client(executor, ingester).download_and_ingest(_query())

    assert result == ()
    assert ingester.calls == []


def test_each_manifest_keeps_the_request_that_produced_its_package() -> None:
    """A partitioned run issues several requests: provenance must not collapse."""
    other = RequestId("0f5d1c3e-2b47-4a1e-9d6b-5c8f0a7e4b21")
    first = Package(PackageId("PKG-A"), b"zipA")
    second = Package(PackageId("PKG-B"), b"zipB")
    executor = FakeExecutor(
        DownloadOutcome(
            request_id=other,  # the LAST executed request
            state=RequestState.COMPLETED,
            classification=ErrorClassification.OK,
            batches=(RequestPackages(RID, (first,)), RequestPackages(other, (second,))),
        )
    )
    ingester = FakeIngester()

    _client(executor, ingester).download_and_ingest(_query())

    assert [(pkg.package_id, m.request_id) for pkg, m in ingester.calls] == [
        (PackageId("PKG-A"), RID),
        (PackageId("PKG-B"), other),
    ]


# --- download(): evidence, and stopping before extraction (CLI-4D) -----------


class FakeSink:
    """Records what the source sink was asked to persist, in order."""

    def __init__(self) -> None:
        self.calls: list[tuple[Manifest, bytes]] = []

    def store(self, manifest: Manifest, content: bytes) -> None:
        self.calls.append((manifest, content))


class ExplodingIngester:
    """Fails loudly if the Download-only path ever extracts or ingests."""

    def ingest(self, package: Package, manifest: Manifest) -> tuple[ExtractedXml, ...]:
        raise AssertionError("download() must not extract")


def _downloader(executor: FakeExecutor, sink: FakeSink | None = None) -> SatDownloadClient:
    return SatDownloadClient(
        executor=executor,
        ingester=ExplodingIngester(),
        clock=FakeClock(),
        versions=VERSIONS,
        policy_version=POLICY_VERSION,
        sink=sink if sink is not None else FakeSink(),
    )


def test_download_stores_one_package_and_stops_before_extraction() -> None:
    content = b"PK\x03\x04zip"
    package = Package(PackageId(f"{RID}_01"), content)
    outcome = DownloadOutcome(
        request_id=RID,
        state=RequestState.COMPLETED,
        classification=ErrorClassification.OK,
        batches=(RequestPackages(RID, (package,)),),
    )
    sink = FakeSink()

    run = _downloader(FakeExecutor(outcome), sink).download(_query())

    assert run.outcome is outcome  # the canonical outcome, untouched
    assert len(run.artifacts) == 1
    manifest = run.artifacts[0]
    assert manifest.request_id == RID
    assert manifest.package_id == package.package_id
    assert manifest.sha256 == sha256_hex(content)
    assert manifest.downloaded_at == NOW
    assert manifest.policy_version == POLICY_VERSION
    assert sink.calls == [(manifest, content)]  # the very manifest we retained


def test_download_stores_every_package_of_one_request_in_order() -> None:
    first = Package(PackageId(f"{RID}_01"), b"zip1")
    second = Package(PackageId(f"{RID}_02"), b"zip2")
    outcome = DownloadOutcome(
        request_id=RID,
        state=RequestState.COMPLETED,
        classification=ErrorClassification.OK,
        batches=(RequestPackages(RID, (first, second)),),
    )
    sink = FakeSink()

    run = _downloader(FakeExecutor(outcome), sink).download(_query())

    assert [manifest.request_id for manifest in run.artifacts] == [RID, RID]
    assert [manifest.package_id for manifest in run.artifacts] == [
        first.package_id,
        second.package_id,
    ]
    assert [content for _, content in sink.calls] == [b"zip1", b"zip2"]


def test_download_never_attributes_a_package_to_the_last_request() -> None:
    """The regression guard: three requests, and only the batches know who is who."""
    req_a = RequestId("11111111-1111-4111-8111-111111111111")
    req_b = RequestId("22222222-2222-4222-8222-222222222222")
    req_c = RequestId("33333333-3333-4333-8333-333333333333")
    pkg_a = Package(PackageId("PKG-A"), b"zipA")
    pkg_b = Package(PackageId("PKG-B"), b"zipB")
    pkg_c = Package(PackageId("PKG-C"), b"zipC")
    outcome = DownloadOutcome(
        request_id=req_c,  # the LAST executed request, NOT package provenance
        state=RequestState.COMPLETED,
        classification=ErrorClassification.OK,
        batches=(
            RequestPackages(req_a, (pkg_a,)),
            RequestPackages(req_b, (pkg_b,)),
            RequestPackages(req_c, (pkg_c,)),
        ),
    )

    run = _downloader(FakeExecutor(outcome)).download(_query())

    assert [(manifest.package_id, manifest.request_id) for manifest in run.artifacts] == [
        (PackageId("PKG-A"), req_a),
        (PackageId("PKG-B"), req_b),
        (PackageId("PKG-C"), req_c),
    ]


def test_download_of_an_empty_outcome_stores_nothing() -> None:
    outcome = DownloadOutcome(
        request_id=RID,
        state=RequestState.COMPLETED,
        classification=ErrorClassification.NOT_FOUND,
        batches=(),
    )
    sink = FakeSink()

    run = _downloader(FakeExecutor(outcome), sink).download(_query())

    assert run.artifacts == ()
    assert sink.calls == []  # no placeholder evidence for a window with no packages
    assert run.outcome is outcome


def test_download_without_a_sink_refuses_instead_of_crashing() -> None:
    # The constructor stays source-compatible with the ingest-only client, so the
    # Download-only path has to say what it is missing rather than raise AttributeError.
    client = SatDownloadClient(
        executor=FakeExecutor(
            DownloadOutcome(
                request_id=RID,
                state=RequestState.COMPLETED,
                classification=ErrorClassification.OK,
                batches=(),
            )
        ),
        ingester=FakeIngester(),
        clock=FakeClock(),
        versions=VERSIONS,
    )

    with pytest.raises(ValueError, match="sink"):
        client.download(_query())


# --- download_and_ingest_run(): the same chain with its evidence attached ---------


def test_ingest_run_reports_outcome_artifacts_and_xmls() -> None:
    """The downloader reports what it retained, so the facade must hand it all three."""
    first = Package(PackageId(f"{RID}_01"), b"zip1")
    second = Package(PackageId(f"{RID}_02"), b"zip2")
    outcome = DownloadOutcome(
        request_id=RID,
        state=RequestState.COMPLETED,
        classification=ErrorClassification.OK,
        batches=(RequestPackages(RID, (first, second)),),
    )
    extracted = (ExtractedXml("u1", "ingreso", sha256_hex(b"<x/>")),)

    run = _client(FakeExecutor(outcome), FakeIngester(result=extracted)).download_and_ingest_run(
        _query()
    )

    assert run.outcome is outcome
    assert [manifest.package_id for manifest in run.artifacts] == [
        first.package_id,
        second.package_id,
    ]
    assert [manifest.sha256 for manifest in run.artifacts] == [
        sha256_hex(b"zip1"),
        sha256_hex(b"zip2"),
    ]
    # The double answers the same tuple per package, so the flattened list has two.
    assert run.extracted == extracted * len(run.artifacts)


def test_ingest_run_and_the_m1_signature_cannot_disagree() -> None:
    """``download_and_ingest`` is the same run, so one call must equal the other's tuple."""
    outcome = DownloadOutcome(
        request_id=RID,
        state=RequestState.COMPLETED,
        classification=ErrorClassification.NOT_FOUND,
        batches=(),
    )
    extracted = (ExtractedXml("u1", "pago", "h"),)
    client = _client(FakeExecutor(outcome), FakeIngester(result=extracted))

    assert (
        client.download_and_ingest(_query()) == client.download_and_ingest_run(_query()).extracted
    )
