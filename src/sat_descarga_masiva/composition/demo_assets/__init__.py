"""The demo's committed evidence: a synthetic constancia, two CFDI files and their package.

The desktop demo processes a package the user never downloaded, so the bytes it processes
have to be *in the wheel*: an application that reached for ``tests/fixtures`` would ship a
demo that only works from a checkout. The assets are all synthetic and all committed:

- ``constancia_situacion_fiscal.pdf`` — a real PDF that the real `PdfCsfParser` reads: pypdf
  extracts its text and §7a's field-bounded rules decide the identity. A hard-coded ``CsfData``
  would prove nothing about onboarding, so this file is the input to it.
- ``cfdi_ingreso_4_0.xml`` — a CFDI 4.0 the demo *receives* (emisor != receptor = the demo
  client), whose concept carries the ``ClaveProdServ`` the demo mapping classifies.
- ``cfdi_ingreso_3_3.xml`` — a CFDI 3.3, which §11 says is *never* a partial parse: the
  projection quarantines it, so one run honestly produces both outcomes.
- ``paquete.zip`` — the two members and nothing else, built deterministically so the committed
  file is byte-for-byte a fresh build (see :func:`build_package_bytes`).

Why this lives in ``composition``: naming a concrete asset is exactly what a composition root
is for, and ``application``/``domain`` must never learn where demo bytes come from.

The certificate RFC is the demo RFC: §7a's three-way check compares the configured RFC, the
certificate's and the constancia's, and all three are synthetic here (B5 keeps them public —
an RFC is printed on every invoice, and no key material exists).
"""

from __future__ import annotations

import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from io import BytesIO
from typing import Final

from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.model.manifest import Manifest, build_manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import Package
from sat_descarga_masiva.domain.model.source import sha256_hex
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc

__all__ = [
    "CFDI_3_3",
    "CFDI_4_0",
    "CONSTANCIA",
    "DEMO_CLAVE_PROD_SERV",
    "DEMO_RFC",
    "MEMBERS",
    "PACKAGE",
    "PROJECTED_UUID",
    "QUARANTINED_UUID",
    "DemoAssets",
    "build_package_bytes",
    "cert_rfc",
    "constancia_bytes",
    "demo_manifest",
    "demo_package",
    "package_bytes",
    "package_id",
    "read",
    "resolve",
]

#: The contributor the demo onboards: the RFC the menu's read model already names.
DEMO_RFC: Final[str] = "AAA010101AAA"

#: The product code the demo mapping classifies (§8a/mapping-config's second edge). A
#: *received* purchase states no account role, so the client's chart supplies one.
DEMO_CLAVE_PROD_SERV: Final[str] = "84111506"

#: The TFD UUID of the CFDI 4.0 member: the identity the projection decides on (§6).
PROJECTED_UUID: Final[str] = "5f2f7a2e-1c1f-4e0b-9a3f-6d0a1b2c3d4e"
#: The TFD UUID of the CFDI 3.3 member. It is only ever a label: the projection quarantines
#: that document before any identity is used.
QUARANTINED_UUID: Final[str] = "9b8b7a6c-5d4e-4f3a-2b1c-0d9e8f7a6b5c"

CONSTANCIA: Final[str] = "constancia_situacion_fiscal.pdf"
CFDI_4_0: Final[str] = "cfdi_ingreso_4_0.xml"
CFDI_3_3: Final[str] = "cfdi_ingreso_3_3.xml"
PACKAGE: Final[str] = "paquete.zip"

#: The package's members, in order and by name. SAT names a member after its TFD UUID, and so
#: does the extractor: the member's stem *is* the artifact's uuid.
MEMBERS: Final[tuple[str, str]] = (
    f"{PROJECTED_UUID}.xml",
    f"{QUARANTINED_UUID}.xml",
)

_MEMBER_SOURCE: Final[Mapping[str, str]] = dict(zip(MEMBERS, (CFDI_4_0, CFDI_3_3), strict=True))

#: The instant every member is stamped with. Fixed, because a zip stores per-member
#: timestamps: a build that used ``now`` would produce different bytes on every run.
PACKAGE_TIMESTAMP: Final[tuple[int, int, int, int, int, int]] = (2026, 11, 1, 0, 0, 0)

#: ``ZipInfo.create_system`` for POSIX. Pinned rather than inherited: on Windows ``zipfile``
#: writes ``0`` (MS-DOS), which changes the central directory and therefore every byte.
_POSIX: Final[int] = 3

#: The package the demo "downloaded" (§6): one id, one request, stated once.
_DEMO_PACKAGE_ID: Final[str] = "4e80345d-917f-40bb-a98f-4a73939353c5_01"
_DEMO_REQUEST_ID: Final[str] = "4e80345d-917f-40bb-a98f-4a73939353c5"
_DEMO_DOWNLOADED_AT: Final[datetime] = datetime(2026, 11, 1, 7, 45, tzinfo=UTC)


def read(name: str) -> bytes:
    """One committed asset's bytes, resolved through ``importlib.resources``.

    A packaged installation need not have a real directory behind this module, so the resource
    is read through the loader rather than through ``__file__``.
    """
    return files(__name__).joinpath(name).read_bytes()


def constancia_bytes() -> bytes:
    """The synthetic constancia: the input onboarding parses (§7a)."""
    return read(CONSTANCIA)


def cert_rfc() -> Rfc:
    """The certificate's RFC. No certificate exists, and §7a needs only the claim."""
    return Rfc(DEMO_RFC)


def build_package_bytes() -> bytes:
    """The package, built from the two members with every variable pinned.

    Member order, timestamps, attributes and **compression** are stated here, so two builds
    are the same bytes — which is what lets the committed file be checked against a fresh
    build instead of trusted.

    ``ZIP_STORED``, not ``ZIP_DEFLATED``, is what makes that guarantee hold across machines:
    a stored member has no deflate stream, so no zlib build (1.2.x, 1.3, zlib-ng) and no
    ``compresslevel`` default can change a single byte. A deflated archive would be
    reproducible only on the machine whose zlib compressed it, which is exactly the failure
    the byte comparison used to have. The package is two small XML members, so the space a
    compressor would save is not worth a guarantee that depends on the packager's libc.

    ``create_system`` is pinned to POSIX so the central directory says the same thing on
    Windows, where ``zipfile`` would otherwise write ``0`` and every byte offset would shift
    with it.
    """
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for member in MEMBERS:
            info = zipfile.ZipInfo(member, date_time=PACKAGE_TIMESTAMP)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = _POSIX
            info.external_attr = 0o600 << 16
            archive.writestr(info, read(_MEMBER_SOURCE[member]))
    return buffer.getvalue()


def package_bytes() -> bytes:
    """The committed package (not a rebuild: this is the artifact the demo processes)."""
    return read(PACKAGE)


def package_id() -> PackageId:
    """The package's SAT identity."""
    return PackageId(_DEMO_PACKAGE_ID)


def demo_package() -> Package:
    """The downloaded package, as the Process flow receives it (§6)."""
    return Package(package_id(), package_bytes())


def demo_manifest() -> Manifest:
    """The manifest that describes *this* package: its hash is the bytes it carries."""
    return build_manifest(
        sha256=sha256_hex(package_bytes()),
        client_rfc=Rfc(DEMO_RFC),
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_id=RequestId(_DEMO_REQUEST_ID),
        package_id=package_id(),
        downloaded_at=_DEMO_DOWNLOADED_AT,
        satcfdi_version="26.8",
        application_version="0.1.0",
        query=DownloadQuery(
            service=ServiceType.CFDI,
            direction=Direction.RECIBIDOS,
            request_type=RequestType.CFDI,
            date_range=DateRange(datetime(2026, 11, 1), datetime(2026, 11, 30, 23, 59, 59)),
            rfc_solicitante=Rfc(DEMO_RFC),
            document_status=DocumentStatus.VIGENTE,
        ),
        policy_version=1,
    )


@dataclass(frozen=True)
class DemoAssets:
    """Everything one Process run needs from the demo: the package and the identity.

    Resolved once, at composition time, so a packaged installation that lost an asset says so
    in the screen's own view (``available=False``) instead of failing mid-run.
    """

    package: Package
    manifest: Manifest
    csf: bytes
    client_rfc: Rfc
    cert_rfc: Rfc


def resolve() -> DemoAssets | None:
    """All the assets, or ``None`` when they cannot be read from this installation.

    ``None`` is the honest answer to "can this build demo the process flow?": a wheel that
    shipped without its data files answers no, and the screen disables the operation rather
    than pretending a run happened.
    """
    try:
        return DemoAssets(
            package=demo_package(),
            manifest=demo_manifest(),
            csf=constancia_bytes(),
            client_rfc=Rfc(DEMO_RFC),
            cert_rfc=cert_rfc(),
        )
    except (OSError, ValueError):
        return None
