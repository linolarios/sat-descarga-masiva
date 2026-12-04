"""Seed a taxpayer's evidence from a package ZIP — the supported offline way in (§6, §7).

A run reads evidence from ``<data_root>/<RFC>/source``: the raw package under
``source/raw/<sha256>.zip`` and its sidecar, and the XMLs the extraction derived under
``source/extracted/<tipo>/``. A download creates all of that; this tool creates the same
thing from a package a person already has, so an accountant can test the workflow without a
live SAT session.

It is deliberately **not** a screen button: it is a developer/QA entry point, and it writes
through the *same* use case a download uses (``IngestDownloadedPackageUseCase``), so the raw
store's hash check and the extractor's guards are the ones that judge the bytes. A ZIP that
does not match the manifest built for it is refused, never "repaired".

Usage::

    python -m sat_descarga_masiva.composition.seed_evidence \\
        --data-root ~/datos --client AAA010101AAA --package evidencia.zip

The manifest it builds is §6's own: the package's digest, the client, the service and
direction, a synthetic request id derived from the digest (deterministic, so seeding twice
writes one manifest), and the query the evidence stands for. ``--period`` names that month.
"""

from __future__ import annotations

import argparse
import calendar
import sys
from datetime import UTC, datetime
from pathlib import Path

from sat_descarga_masiva.application.policies.extraction import ExtractionPolicy
from sat_descarga_masiva.application.use_cases.ingest_downloaded_package import (
    IngestDownloadedPackageUseCase,
)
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
from sat_descarga_masiva.domain.model.value_objects import (
    DateRange,
    PackageId,
    RequestId,
    Rfc,
)
from sat_descarga_masiva.infrastructure.client_layout import client_paths, known_clients
from sat_descarga_masiva.infrastructure.sat.extract.extractor import SafeZipExtractor
from sat_descarga_masiva.infrastructure.source.filesystem_sink import (
    FilesystemSourceArtifactSink,
)

__all__ = ["APPLICATION_VERSION", "SATCFDI_VERSION", "seed"]

DESIGN_YEAR = 2026
DESIGN_MONTH = 11

APPLICATION_VERSION = "0.1.0"
SATCFDI_VERSION = "26.8"

#: The extraction bounds a launch uses. A seed must not accept a package a run would refuse.
_EXTRACTION = ExtractionPolicy(max_total_bytes=64 * 1024 * 1024, max_entries=1_000)


def seed(data_root: Path, client: str, package: Path, *, period: str | None = None) -> int:
    """Store and extract ``package`` as ``client``'s evidence; answer how many XMLs landed."""
    rfc = Rfc(client)
    if client not in known_clients(data_root):
        raise SystemExit(
            f"{data_root} has no {client} folder: create {data_root / client}/identidad with"
            " the constancia (and the client's chart under mappings/) before seeding"
        )
    content = package.read_bytes()
    digest = sha256_hex(content)
    paths = client_paths(data_root, client)
    ingestion = IngestDownloadedPackageUseCase(
        sink=FilesystemSourceArtifactSink(paths.source),
        extractor=SafeZipExtractor(paths.source, _EXTRACTION),
    )
    artifacts = ingestion.ingest(
        Package(PackageId(f"{digest[:32]}_01"), content),
        _manifest(digest, rfc, period),
    )
    print(
        f"seeded {client}: {len(artifacts)} artifact(s) and 1 package under {paths.source}",
        file=sys.stderr,
    )
    return len(artifacts)


def _manifest(digest: str, rfc: Rfc, period: str | None) -> Manifest:
    """The §6 manifest this package is stored under — deterministic for a given package."""
    query = _query(rfc, period)
    return build_manifest(
        sha256=digest,
        client_rfc=rfc,
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_id=RequestId(f"{digest[:32]}"),
        package_id=PackageId(f"{digest[:32]}_01"),
        downloaded_at=datetime(2026, 11, 1, tzinfo=UTC),
        satcfdi_version=SATCFDI_VERSION,
        application_version=APPLICATION_VERSION,
        query=query,
        policy_version=1,
    )


def _query(rfc: Rfc, period: str | None) -> DownloadQuery:
    """The month the evidence stands for: ``YYYY-MM``, or the design instant's month."""
    year, month = (DESIGN_YEAR, DESIGN_MONTH)
    if period:
        head, _, tail = period.partition("-")
        year, month = int(head), int(tail)
    last_day = calendar.monthrange(year, month)[1]
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(year, month, 1), datetime(year, month, last_day, 23, 59)),
        rfc_solicitante=rfc,
        document_status=DocumentStatus.VIGENTE,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed a taxpayer's CFDI evidence (§6).")
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--client", required=True)
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--period", default=None, help="YYYY-MM the evidence stands for")
    args = parser.parse_args(argv)
    seed(args.data_root.expanduser(), args.client, args.package, period=args.period)
    return 0


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
