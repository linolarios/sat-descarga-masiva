"""The downloader's wiring, proven end to end against a fake SAT boundary (§6, §7).

What this pins is the composition root, not the engine (the use case has its own suite):
that ``build_downloader`` really assembles the real executor, the real ingest use case,
the real filesystem evidence store and the real extractor, that polling waits instead of
spinning, and that a second run over the same month changes nothing on disk.

No network, no FIEL bytes and no ``satcfdi`` session: the FIEL resolver is replaced and
the gateway is injected, which is exactly the two seams ``build_downloader`` offers.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from sat_descarga_masiva.composition import downloader as composition
from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification, SatStatusCode
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import Package, SubmitResult, VerificationResult
from sat_descarga_masiva.domain.model.source import sha256_hex
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc
from sat_descarga_masiva.facade.client import SatDownloadClient
from sat_descarga_masiva.infrastructure.credentials.client_fiel import ResolvedFiel
from sat_descarga_masiva.infrastructure.source.codec import manifest_from_dict

RFC = Rfc("AAA010101AAA")
INGRESO = b'<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" TipoDeComprobante="I"/>'
"""One real CFDI shape: the extractor classifies by ``TipoDeComprobante``, not by name."""


# --- doubles -------------------------------------------------------------------


def _package_bytes(name: str = "abc123") -> bytes:
    """A real ZIP: the store hashes the bytes and the extractor opens the archive."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{name}.xml", INGRESO)
    return buffer.getvalue()


class _Identity:
    """Structural stand-in for a ``SigningIdentity``; nothing here signs anything."""

    rfc = RFC.value
    cer_base64 = "x"

    def sign(self, data: bytes) -> bytes:
        return b"sig"


class _RecordingSleeper:
    """Records the waits the run asked for, so "no spin" is a fact and not a hope."""

    def __init__(self) -> None:
        self.delays: list[timedelta] = []

    def sleep(self, delay: timedelta) -> None:
        self.delays.append(delay)


class _NullReporter:
    """The passive observer the engine is promised: it records nothing and raises never."""

    def waiting(self, activity: object) -> None:
        return

    def units_completed(self, progress: object) -> None:
        return


class _FixedClock:
    """A clock that stands still, so the polling deadline cannot be reached by waiting."""

    def now(self) -> datetime:
        return datetime(2026, 1, 31, 12, tzinfo=UTC)


class _FakeSat:
    """PROCESSING once, then COMPLETED with one package — so a real wait must happen."""

    def __init__(self) -> None:
        self.authentications = 0
        self.verifications = 0
        self.queries: list[DownloadQuery] = []
        self.downloaded: list[PackageId] = []
        self.content = _package_bytes()

    def authenticate(self, identity: object) -> AccessToken:
        self.authentications += 1
        issued = datetime(2026, 1, 31, 12, tzinfo=UTC)
        return AccessToken("scripted-token", issued, issued + timedelta(minutes=5))

    def request(self, query: DownloadQuery, token: AccessToken) -> SubmitResult:
        self.queries.append(query)
        return SubmitResult(RequestId(str(uuid4())), SatStatusCode("5000"), "Solicitud Aceptada")

    def verify(self, request_id: RequestId, rfc: Rfc, token: AccessToken) -> VerificationResult:
        self.verifications += 1
        if self.verifications == 1:
            return VerificationResult(
                state=RequestState.PROCESSING, cod_estatus=SatStatusCode("5000")
            )
        return VerificationResult(
            state=RequestState.COMPLETED,
            cod_estatus=SatStatusCode("5000"),
            numero_cfdis=1,
            mensaje="Solicitud Aceptada",
            ids_paquetes=(PackageId("PKG-1"),),
        )

    def download(self, package_id: PackageId, rfc: Rfc, token: AccessToken) -> Package:
        self.downloaded.append(package_id)
        return Package(package_id, self.content)


class _FakeResolver:
    """``ClientFielResolver`` without a certificate: the run's FIEL is not what is tested."""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs

    def resolve_material(self, client: str) -> ResolvedFiel:
        return ResolvedFiel(identity=_Identity(), certificate=b"", private_key=b"", password="")


def _query(direction: Direction = Direction.EMITIDOS) -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=direction,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, 1, 1), datetime(2026, 1, 31, 23, 59, 59)),
        rfc_solicitante=RFC,
        document_status=DocumentStatus.TODOS,
    )


# --- the wired downloader ------------------------------------------------------


@pytest.fixture
def wired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[SatDownloadClient, _FakeSat, _RecordingSleeper, Path]:
    """The real graph, with only the FIEL bytes and the SAT boundary replaced."""
    root = tmp_path / "datos"
    (root / RFC.value / "identidad").mkdir(parents=True)
    monkeypatch.setattr(composition, "ClientFielResolver", _FakeResolver)
    sat = _FakeSat()
    sleeper = _RecordingSleeper()
    client = composition.build_downloader(
        data_root=root,
        taxpayer=RFC.value,
        password="secreto",
        environment="pruebas",
        progress=_NullReporter(),
        application_version="0.1.0-test",
        gateway=sat,
        clock=_FixedClock(),
        sleeper=sleeper,
        satcfdi_version="26.8.0",
    )
    return client, sat, sleeper, root


def _source(root: Path) -> Path:
    return root / RFC.value / "source"


def test_a_run_waits_between_polls_instead_of_spinning(
    wired: tuple[SatDownloadClient, _FakeSat, _RecordingSleeper, Path],
) -> None:
    """``ThreadSleeper`` is what production gets; a no-op sleeper would hammer the SAT."""
    client, sat, sleeper, _root = wired

    run = client.download_and_ingest_run(_query())

    assert run.outcome.classification is ErrorClassification.OK
    assert sat.verifications == 2  # PROCESSING, then COMPLETED
    assert sleeper.delays == [timedelta(seconds=1)]  # the policy's initial delay


def test_the_package_is_stored_as_raw_evidence_with_its_manifest(
    wired: tuple[SatDownloadClient, _FakeSat, _RecordingSleeper, Path],
) -> None:
    client, sat, _sleeper, root = wired

    run = client.download_and_ingest_run(_query())

    raw = _source(root) / "raw"
    zips = sorted(raw.glob("*.zip"))
    assert len(zips) == 1
    sha = sha256_hex(zips[0].read_bytes())
    assert zips[0].name == f"{sha}.zip"  # the name is the content hash (§6)
    sidecar = raw / f"{sha}.manifest.json"
    assert sidecar.is_file()
    manifest = manifest_from_dict(json.loads(sidecar.read_text(encoding="utf-8")))
    assert manifest.sha256 == sha
    assert manifest.client_rfc == RFC
    assert manifest.direction is Direction.EMITIDOS
    assert manifest.package_id == PackageId("PKG-1")
    assert manifest.application_version == "0.1.0-test"
    assert manifest.satcfdi_version == "26.8.0"
    assert manifest.query == sat.queries[0]
    # the facade reported exactly the evidence that landed
    assert [artifact.sha256 for artifact in run.artifacts] == [sha]


def test_the_xml_is_extracted_into_its_tipo_folder(
    wired: tuple[SatDownloadClient, _FakeSat, _RecordingSleeper, Path],
) -> None:
    client, _sat, _sleeper, root = wired

    run = client.download_and_ingest_run(_query())

    extracted = sorted((_source(root) / "extracted" / "ingreso").glob("*.xml"))
    assert [path.read_bytes() for path in extracted] == [INGRESO]
    assert [artifact.tipo for artifact in run.extracted] == ["ingreso"]


def test_a_second_run_over_the_same_month_changes_nothing(
    wired: tuple[SatDownloadClient, _FakeSat, _RecordingSleeper, Path],
) -> None:
    """The same query twice: SAT answers again, the evidence store refuses to duplicate."""
    client, _sat, _sleeper, root = wired

    first = client.download_and_ingest_run(_query())
    second = client.download_and_ingest_run(_query())

    assert [artifact.sha256 for artifact in second.artifacts] == [
        artifact.sha256 for artifact in first.artifacts
    ]
    raw = _source(root) / "raw"
    assert len(list(raw.glob("*.zip"))) == 1
    assert len(list(raw.glob("*.manifest.json"))) == 1
    assert len(list((_source(root) / "extracted" / "ingreso").glob("*.xml"))) == 1


def test_no_database_is_created_beside_the_taxpayer(
    wired: tuple[SatDownloadClient, _FakeSat, _RecordingSleeper, Path],
) -> None:
    """Request ids are the only state, and they live in memory (§7: no second store)."""
    client, _sat, _sleeper, root = wired

    client.download_and_ingest_run(_query())

    assert list(root.rglob("*.sqlite3")) == []
    assert list(root.rglob("*.db")) == []


def test_the_environment_word_reaches_the_mapping() -> None:
    """``build_downloader`` owns the word → environment mapping, and refuses a stranger."""
    assert composition.ENVIRONMENTS["produccion"] is not composition.ENVIRONMENTS["pruebas"]
    with pytest.raises(ValueError, match="unknown SAT environment"):
        composition.build_downloader(
            data_root=Path("/tmp"),
            taxpayer=RFC.value,
            password="x",
            environment="sandbox",
            progress=_NullReporter(),
            application_version="0.1.0-test",
            gateway=_FakeSat(),
        )
