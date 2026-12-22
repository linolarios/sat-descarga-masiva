"""SatGateway adapter contract (AGENT.md §12): proves swappability.

The same behavior assertions run against every SAT-gateway implementation.
Currently only the FakeSatGateway double exists; SatcfdiGateway is added to
GATEWAY_FACTORIES when M1 lands it — the suite then proves interchangeability.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
from typing import cast

import pytest

from sat_descarga_masiva.application.ports.gateways import SatGateway
from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import SatStatusCode
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import Package, SubmitResult, VerificationResult
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import (
    DateRange,
    PackageId,
    RequestId,
    Rfc,
)
from sat_descarga_masiva.infrastructure.sat.gateways.satcfdi_gateway import SatcfdiGateway

RFC = Rfc("AAA010101AAA")
RID = "4e80345d-917f-40bb-a98f-4a73939353c5"


class FakeClock:
    def now(self) -> datetime:
        return datetime(2026, 1, 1)


class FakeSat:
    """Double for satcfdi.pacs.sat.SAT (the subset SatcfdiGateway uses)."""

    def recover_comprobante_received_request(self, **kwargs: object) -> dict[str, object]:
        return {"IdSolicitud": RID, "CodEstatus": "5000", "Mensaje": "Solicitud Aceptada"}

    def recover_comprobante_emitted_request(self, **kwargs: object) -> dict[str, object]:
        return {"IdSolicitud": RID, "CodEstatus": "5000", "Mensaje": "Solicitud Aceptada"}

    def recover_comprobante_status(self, id_solicitud: str) -> dict[str, object]:
        return {
            "EstadoSolicitud": 3,
            "CodEstatus": "5000",
            "NumeroCFDIs": 1,
            "Mensaje": "Solicitud Aceptada",
            "IdsPaquetes": [f"{RID}_01"],
        }

    def recover_comprobante_download(self, id_paquete: str) -> tuple[dict[str, object], str]:
        return ({"CodEstatus": "5000"}, base64.b64encode(b"PK\x03\x04zip").decode("ascii"))


class FakeSatEmpty(FakeSat):
    """The same SAT double, whose completed request has no package list at all (§6).

    satcfdi omits `IdsPaquetes` when a completed request carries no packages, so the
    adapter must default it instead of assuming the key is present.
    """

    def recover_comprobante_status(self, id_solicitud: str) -> dict[str, object]:
        return {
            "EstadoSolicitud": 3,
            "CodEstatus": "5000",
            "NumeroCFDIs": 0,
            "Mensaje": "Solicitud Aceptada",
        }


def _query() -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, 1, 1), datetime(2026, 1, 31)),
        rfc_solicitante=RFC,
        document_status=DocumentStatus.VIGENTE,
    )


def _query_emitidos() -> DownloadQuery:
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.EMITIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, 1, 1), datetime(2026, 1, 31)),
        rfc_solicitante=RFC,
        document_status=DocumentStatus.TODOS,
    )


class FakeSatGateway:
    """In-memory SAT gateway double implementing the four gateway ports."""

    def authenticate(self, identity: object) -> AccessToken:
        now = datetime(2026, 1, 1)
        return AccessToken("t", now, now + timedelta(minutes=30))

    def request(self, query: DownloadQuery, token: AccessToken) -> SubmitResult:
        return SubmitResult(RequestId(RID), SatStatusCode("5000"), "Solicitud Aceptada")

    def verify(self, request_id: RequestId, rfc: Rfc, token: AccessToken) -> VerificationResult:
        return VerificationResult(
            state=RequestState.COMPLETED,
            cod_estatus=SatStatusCode("5000"),
            numero_cfdis=1,
            mensaje="Solicitud Aceptada",
            ids_paquetes=(PackageId(f"{RID}_01"),),
        )

    def download(self, package_id: PackageId, rfc: Rfc, token: AccessToken) -> Package:
        return Package(package_id, b"PK\x03\x04zip")


class FakeIdentity:
    """Minimal SigningIdentity double for authenticate()."""

    rfc = "AAA010101AAA"
    cer_base64 = "x"

    def sign(self, data: bytes) -> bytes:
        return b"sig"


def _fake_conforms(g: FakeSatGateway) -> SatGateway:
    """mypy proof that FakeSatGateway satisfies the SatGateway Protocol (AGENT.md §12)."""
    return g


def _satcfdi_factory() -> SatcfdiGateway:
    """Build SatcfdiGateway over the FakeSat double (no live SAT in unit tests)."""
    return SatcfdiGateway(sat=FakeSat(), signer=FakeIdentity(), clock=FakeClock())


def _satcfdi_conforms(g: SatcfdiGateway) -> SatGateway:
    """mypy proof that SatcfdiGateway satisfies the SatGateway Protocol (§12)."""
    return g


GATEWAY_FACTORIES = [
    pytest.param(FakeSatGateway, id="FakeSatGateway"),
    pytest.param(_satcfdi_factory, id="SatcfdiGateway"),
]


class FakeSatGatewayEmptyPackages(FakeSatGateway):
    """The same double, whose request completed with nothing left to download."""

    def verify(self, request_id: RequestId, rfc: Rfc, token: AccessToken) -> VerificationResult:
        return VerificationResult(
            state=RequestState.COMPLETED,
            cod_estatus=SatStatusCode("5000"),
            numero_cfdis=0,
            mensaje="Solicitud Aceptada",
            ids_paquetes=(),
        )


def _satcfdi_empty_factory() -> SatcfdiGateway:
    """SatcfdiGateway over a SAT double whose response carries no package list."""
    return SatcfdiGateway(sat=FakeSatEmpty(), signer=FakeIdentity(), clock=FakeClock())


# The same behavior assertions, for the "completed, no packages" response shape (§6).
EMPTY_GATEWAY_FACTORIES = [
    pytest.param(FakeSatGatewayEmptyPackages, id="FakeSatGateway"),
    pytest.param(_satcfdi_empty_factory, id="SatcfdiGateway"),
]


@pytest.fixture(params=EMPTY_GATEWAY_FACTORIES)
def empty_gateway(request: pytest.FixtureRequest) -> SatGateway:
    return cast(SatGateway, request.param())


@pytest.fixture(params=GATEWAY_FACTORIES)
def gateway(request: pytest.FixtureRequest) -> SatGateway:
    return cast(SatGateway, request.param())


def test_authenticate_returns_repr_safe_token(gateway: SatGateway) -> None:
    token = gateway.authenticate(FakeIdentity())
    assert token.is_valid(datetime(2026, 1, 1))
    assert repr(token) == "AccessToken(***)"


def test_request_returns_request_id_and_ok(gateway: SatGateway) -> None:
    token = gateway.authenticate(FakeIdentity())
    result = gateway.request(_query(), token)
    assert result.request_id is not None
    assert result.cod_estatus.value == "5000"


def test_verify_returns_completed_with_packages(gateway: SatGateway) -> None:
    token = gateway.authenticate(FakeIdentity())
    result = gateway.verify(RequestId(RID), RFC, token)
    assert result.state is RequestState.COMPLETED
    assert len(result.ids_paquetes) == 1


def test_download_returns_package_with_matching_id(gateway: SatGateway) -> None:
    token = gateway.authenticate(FakeIdentity())
    pid = PackageId(f"{RID}_01")
    package = gateway.download(pid, RFC, token)
    assert package.package_id == pid
    assert package.content


def test_request_emitidos_returns_request_id(gateway: SatGateway) -> None:
    token = gateway.authenticate(FakeIdentity())
    result = gateway.request(_query_emitidos(), token)
    assert result.request_id is not None
    assert result.cod_estatus.value == "5000"


def test_verify_with_no_packages_is_completed_with_zero_packages(
    empty_gateway: SatGateway,
) -> None:
    """ "Nothing to download yet" is a completed empty result, never a failure (§6)."""
    token = empty_gateway.authenticate(FakeIdentity())
    result = empty_gateway.verify(RequestId(RID), RFC, token)
    assert result.state is RequestState.COMPLETED
    assert result.cod_estatus.value == "5000"
    assert result.ids_paquetes == ()
    assert result.numero_cfdis == 0


class FakeSatNoState(FakeSat):
    """SAT answered with EstadoSolicitud 0 and an error code (a request it does not know)."""

    def recover_comprobante_status(self, id_solicitud: str) -> dict[str, object]:
        return {
            "EstadoSolicitud": 0,
            "CodEstatus": "5004",
            "NumeroCFDIs": 0,
            "Mensaje": "No se encontró la solicitud",
        }


def test_state_zero_reads_as_unknown_with_its_event_code() -> None:
    gateway = SatcfdiGateway(sat=FakeSatNoState(), signer=FakeIdentity(), clock=FakeClock())
    result = gateway.verify(RequestId(RID), RFC, gateway.authenticate(FakeIdentity()))
    assert result.state is RequestState.UNKNOWN
    assert result.cod_estatus.value == "5004"
    assert result.ids_paquetes == ()
