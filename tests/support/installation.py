"""A real installation on disk: the taxpayer folder every ``[P]`` run now needs (§7).

Process reads a *taxpayer's own* evidence — ``<root>/<RFC>/identidad/constancia...pdf``,
``<root>/<RFC>/source/{raw,extracted}`` — and books it against that taxpayer's chart at
``<root>/mappings/<RFC>.yaml``. A test that wants to run the flow therefore needs an
installation, not a mock: this module builds one in a ``tmp_path`` using the production
adapters, so the layout and the checks are the ones a real launch meets.

Everything is synthetic and committed (``composition.demo_assets``): the constancia, the
package and the CFDI members. Nothing here is a shortcut around a stage — the package goes
through the raw store and the zip extractor exactly as a download's would.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import yaml

from fixtures.constancia_builder import build_constancia_bytes
from sat_descarga_masiva.application.policies.extraction import ExtractionPolicy
from sat_descarga_masiva.application.ports.accounting import AccountMapping
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.demo_mapping import DemoMappingProvider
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
from sat_descarga_masiva.infrastructure.client_layout import client_paths
from sat_descarga_masiva.infrastructure.sat.extract.extractor import SafeZipExtractor
from sat_descarga_masiva.infrastructure.source.filesystem_sink import FilesystemSourceArtifactSink

__all__ = ["build_installation", "chart_yaml", "constancia_for", "seed_profile", "write_chart"]

#: The extraction bounds a launch uses; a fixture gets the same ones, not looser ones.
_EXTRACTION = ExtractionPolicy(max_total_bytes=64 * 1024 * 1024, max_entries=1_000)

#: The fixed instant every seeded package is stamped with (a fixture, never ``now``).
_STAMP = datetime(2026, 11, 1, tzinfo=UTC)


def constancia_for(rfc: str = demo_assets.DEMO_RFC) -> bytes:
    """A synthetic constancia naming ``rfc``: the input onboarding parses (§7a).

    The demo's committed constancia is used for the demo's RFC — it is the file the demo's
    onboarding has always read — and the fixture builder for anybody else, so a second
    taxpayer onboards as *itself* rather than being refused by §7a's check.
    """
    if rfc == demo_assets.DEMO_RFC:
        return demo_assets.constancia_bytes()
    # The builder's own default is a física with no régime; a taxpayer this application acts
    # for is stated completely, because §7a refuses a constancia it cannot resolve.
    return build_constancia_bytes(
        "Régimen Fiscal: 601 - General de Ley Personas Morales",
        rfc=rfc,
        persona="Persona Moral",
    )


def chart_yaml(rfc: str = demo_assets.DEMO_RFC) -> str:
    """A chart of accounts that resolves every role and classifies the demo's product.

    Built from ``DemoMappingProvider``'s own value object rather than a hand-written YAML, so
    the file a test writes and the chart the demo books against cannot drift: every role a
    rule can name resolves, which is what ``[V]``'s mapping probe asks.
    """
    mapping: AccountMapping = DemoMappingProvider().mapping_for(Rfc(demo_assets.DEMO_RFC))
    payload = {
        "mapping_version": mapping.mapping_version,
        "accounts": {role.value: account for role, account in mapping.accounts.items()},
        "classification": {
            clave: category.value for clave, category in mapping.classification.items()
        },
    }
    return yaml.safe_dump(payload, sort_keys=False)


def write_chart(root: Path, rfc: str = demo_assets.DEMO_RFC, *, text: str | None = None) -> Path:
    """Write ``<root>/mappings/<RFC>.yaml`` and answer its path."""
    folder = root / "mappings"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{rfc}.yaml"
    path.write_text(chart_yaml(rfc) if text is None else text, encoding="utf-8")
    return path


def build_installation(
    root: Path,
    rfc: str = demo_assets.DEMO_RFC,
    *,
    csf: bool = True,
    evidence: bool = True,
    chart: bool = True,
    package: bytes | None = None,
) -> Path:
    """Create one taxpayer's folder under ``root`` and answer the root.

    ``csf``/``evidence``/``chart`` exist so a test can build the *incomplete* installation
    each refusal is about (no constancia, no evidence, no chart of accounts) without
    duplicating the layout. ``package`` replaces the demo's committed ZIP with any other
    deterministic package — the two-taxpayer scenario uses one CFDI both books hold.
    """
    root.mkdir(parents=True, exist_ok=True)
    paths = client_paths(root, rfc)
    paths.identity.mkdir(parents=True, exist_ok=True)
    if csf:
        (paths.identity / "constancia_situacion_fiscal.pdf").write_bytes(constancia_for(rfc))
    if evidence and not any(paths.source.glob("extracted/**/*.xml")):
        content = demo_assets.package_bytes() if package is None else package
        _ingest(paths.source, Rfc(rfc), content)
    if chart:
        write_chart(root, rfc)
    return root


def seed_profile(
    profiles: object,
    root: Path,
    rfc: str = demo_assets.DEMO_RFC,
    *,
    nombre: str = "CONTRIBUYENTE DE PRUEBA",
) -> None:
    """Persist the profile a **configured** installation has, for tests about something else.

    Onboarding belongs to ``[C]`` (Batch 3): a Process run now only *reads* a profile, so a
    test that means "a taxpayer with evidence can be processed" has to start from one that
    was configured. This helper is that starting point — it uses the production parser when
    the constancia is on disk, and a minimal profile when the test deliberately built an
    installation *without* a constancia (so the surface still reports ``csf_unavailable``).

    ``profiles`` is the provider's own repository (``provider.profiles``), not a second
    store: the row is the one a real ``[C]`` import would have written.
    """
    from sat_descarga_masiva.domain.model.contributor import (  # noqa: PLC0415 - test support
        ContributorProfile,
        ContributorProfileRecord,
        PersonaTipo,
        RegimenFiscal,
        SituacionFiscal,
    )
    from sat_descarga_masiva.domain.model.csf import CsfData  # noqa: PLC0415 - test support
    from sat_descarga_masiva.domain.model.source import sha256_hex  # noqa: PLC0415 - test support
    from sat_descarga_masiva.domain.model.value_objects import Rfc  # noqa: PLC0415 - test support
    from sat_descarga_masiva.fiscal.onboarding import (  # noqa: PLC0415 - test support
        resolve_contributor_profile,
    )
    from sat_descarga_masiva.infrastructure.csf.pdf_parser import (  # noqa: PLC0415 - test support
        PdfCsfParser,
    )

    client = Rfc(rfc)
    if profiles.latest(client) is not None:  # type: ignore[attr-defined]
        # Already configured (a second launch over the same database, or [C] validated the
        # constancia it detected): profile versions are immutable, so a second v1 would conflict.
        return
    constancia = client_paths(root, rfc).identity / "constancia_situacion_fiscal.pdf"
    if constancia.is_file():
        content = constancia.read_bytes()
        csf: CsfData = PdfCsfParser().parse(content)
        resolution = resolve_contributor_profile(configured_rfc=client, cert_rfc=client, csf=csf)
        profile = resolution.profile
    else:
        content = b""
        profile = ContributorProfile(
            rfc=client,
            nombre=nombre,
            persona_tipo=PersonaTipo.MORAL,
            regimen_fiscal=RegimenFiscal(code="601", description="General de Ley"),
            situacion_fiscal=SituacionFiscal.ACTIVO,
        )
    now = datetime(2026, 11, 1, tzinfo=UTC)
    profiles.save(  # type: ignore[attr-defined]
        ContributorProfileRecord(
            profile=profile,
            csf_hash=sha256_hex(content),
            csf_obtained_at=now,
            profile_version=1,
            recorded_at=now,
        )
    )


def seed_profiles(profiles: object, root: Path) -> None:
    """Seed one configured profile per taxpayer folder under ``root``.

    A multi-client installation is a real case (two folders, one selected), and a helper that
    seeded only the demo RFC would leave "the other taxpayer" unconfigured — which is a
    different test than the one being written.
    """
    from sat_descarga_masiva.infrastructure.client_layout import (  # noqa: PLC0415 - test support
        discover_clients,
    )

    for rfc in discover_clients(root):
        try:
            seed_profile(profiles, root, rfc)
        except ValueError:  # a folder that is not an RFC (mappings/, output/) is not a client
            continue


def seed_launch(provider: object) -> None:
    """Seed the profile for the taxpayer a freshly-built provider acts for.

    Batch 3 moved onboarding into ``[C]``: ``[P]`` now only *reads* a profile, so a suite
    whose subject is something else (accounting, history, durability) has to start from a
    configured installation. This helper is that starting point, resolved from the provider
    itself so a test does not have to repeat the data root.
    """
    try:
        from sat_descarga_masiva.composition.taxpayer_context import (  # noqa: PLC0415 - see above
            Unavailable,
        )

        context = provider._context()  # noqa: SLF001 - test support, the provider's resolver
    except Exception:  # a launch with no installation to resolve
        return
    if isinstance(context, Unavailable):
        return
    try:
        seed_profile(provider.profiles, context.paths.root.parent, context.rfc.value)  # type: ignore[attr-defined]
    except (OSError, ValueError):
        return


def _ingest(source: Path, rfc: Rfc, content: bytes) -> None:
    """Store the raw package and extract it, exactly as a download's ingestion does."""
    digest = sha256_hex(content)
    package = Package(PackageId(f"{digest[:32]}_01"), content)
    FilesystemSourceArtifactSink(source).store(_manifest(digest, rfc), content)
    SafeZipExtractor(source, _EXTRACTION).extract(package.package_id, content)


def _manifest(digest: str, rfc: Rfc) -> Manifest:
    """The §6 manifest a stored package is filed under: its digest and this taxpayer."""
    query = DownloadQuery(
        service=ServiceType.CFDI,
        direction=Direction.RECIBIDOS,
        request_type=RequestType.CFDI,
        date_range=DateRange(datetime(2026, 11, 1), datetime(2026, 11, 30, 23, 59)),
        rfc_solicitante=rfc,
        document_status=DocumentStatus.VIGENTE,
    )
    return build_manifest(
        sha256=digest,
        client_rfc=rfc,
        service=query.service,
        direction=query.direction,
        request_id=RequestId(digest[:32]),
        package_id=PackageId(f"{digest[:32]}_01"),
        downloaded_at=_STAMP,
        satcfdi_version="26.8",
        application_version="0.1.0",
        query=query,
        policy_version=1,
    )
