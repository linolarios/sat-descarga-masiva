"""Typed protocol results returned by gateways/use-cases."""

from __future__ import annotations

from dataclasses import dataclass, field

from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification, SatStatusCode
from sat_descarga_masiva.domain.model.value_objects import PackageId, RequestId


@dataclass(frozen=True)
class SubmitResult:
    request_id: RequestId | None
    cod_estatus: SatStatusCode
    mensaje: str


@dataclass(frozen=True)
class VerificationResult:
    state: RequestState
    cod_estatus: SatStatusCode
    numero_cfdis: int = 0
    mensaje: str = ""
    ids_paquetes: tuple[PackageId, ...] = field(default_factory=tuple)


@dataclass(frozen=True, repr=False)
class Package:
    package_id: PackageId
    content: bytes

    def __repr__(self) -> str:
        return f"Package(package_id={self.package_id!r}, bytes={len(self.content)})"


@dataclass(frozen=True)
class RequestPackages:
    """The packages produced by exactly one SAT request — the unit of provenance.

    A partitioned logical range issues one SAT request per child, so a package
    can only be attributed to the request that actually produced it (§6/§7).
    """

    request_id: RequestId
    packages: tuple[Package, ...]


@dataclass(frozen=True)
class DownloadOutcome:
    """Result of ExecuteDownloadUseCase: terminal classification + provenance.

    ``classification`` is the semantic contract: a caller decides "nothing
    found" vs "partition the range" vs "quota exhausted" from it, never from
    ``packages`` being empty (§7).

    ``batches`` is authoritative package provenance — every package stays bound
    to the SAT request that produced it. ``request_id``/``state`` describe the
    LAST executed request and are therefore NOT package-level provenance once a
    run has been partitioned. A non-clean terminal outcome carries no batches,
    so nothing can be mis-attributed.
    """

    request_id: RequestId
    state: RequestState
    classification: ErrorClassification
    batches: tuple[RequestPackages, ...]

    @property
    def packages(self) -> tuple[Package, ...]:
        """All downloaded packages, in SAT request order."""
        return tuple(pkg for batch in self.batches for pkg in batch.packages)
