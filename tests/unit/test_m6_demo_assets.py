"""M6-DESKTOP-UI step 7: the demo assets are committed, synthetic and real evidence.

The desktop demo may not invent a result, so the bytes it processes are committed to the
wheel: a synthetic constancia, two synthetic CFDI files and the package that carries them.
What this module pins is that they are *assets*, not fixtures with a special code path:

- the constancia goes through the real `PdfCsfParser` — pypdf and the field-bounded regexes —
  and names the demo contributor the menu already shows;
- the package is built deterministically (fixed member order, fixed timestamps, fixed
  compression) and the committed file is byte-for-byte that build, so a regenerated package
  is a diff and never a silent change;
- the two members are read by the real extractor, the real filesystem reader and the real
  satcfdi parser: one CFDI 4.0 that projects, one CFDI 3.3 that is quarantined by §11's
  "an unsupported version is never a partial parse".

Nothing here asserts a canned outcome: every fact below is what the production parser,
extractor or reader answered.
"""

from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path

from sat_descarga_masiva.application.policies.extraction import ExtractionPolicy
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.domain.model.contributor import PersonaTipo, SituacionFiscal
from sat_descarga_masiva.domain.model.source import sha256_hex
from sat_descarga_masiva.infrastructure.csf.pdf_parser import PdfCsfParser
from sat_descarga_masiva.infrastructure.fiscal.satcfdi_fiscal_parser import SatcfdiFiscalParser
from sat_descarga_masiva.infrastructure.sat.extract.extractor import SafeZipExtractor
from sat_descarga_masiva.infrastructure.source.extracted_reader import FilesystemExtractedXmlReader

POLICY = ExtractionPolicy(max_total_bytes=1024 * 1024, max_entries=100)


# --- the constancia ----------------------------------------------------------


def test_the_committed_constancia_is_read_by_the_real_parser() -> None:
    """§7a needs a parseable CSF; a mock would prove nothing about onboarding."""
    csf = PdfCsfParser().parse(demo_assets.constancia_bytes())

    assert csf.rfc.value == demo_assets.DEMO_RFC
    assert csf.nombre == "ACME SA DE CV"
    assert csf.persona_tipo is PersonaTipo.MORAL
    assert csf.regimen_fiscal.code == "601"
    assert csf.situacion_fiscal is SituacionFiscal.ACTIVO


def test_the_constancia_names_the_client_the_menu_shows() -> None:
    """One RFC across the surface: the constancia, the certificate and the CFDI's receptor."""
    csf = PdfCsfParser().parse(demo_assets.constancia_bytes())

    assert csf.rfc.value == demo_assets.DEMO_RFC
    assert demo_assets.cert_rfc().value == demo_assets.DEMO_RFC


# --- the package ------------------------------------------------------------


def test_the_package_has_exactly_two_xml_members() -> None:
    with zipfile.ZipFile(BytesIO(demo_assets.package_bytes())) as archive:
        assert [info.filename for info in archive.infolist()] == list(demo_assets.MEMBERS)


def test_the_committed_package_is_byte_identical_to_a_fresh_build() -> None:
    """Determinism is the property: member order, timestamps and compression are pinned."""
    assert demo_assets.build_package_bytes() == demo_assets.package_bytes()


def test_the_manifest_describes_the_package_it_carries() -> None:
    manifest = demo_assets.demo_manifest()

    assert manifest.sha256 == sha256_hex(demo_assets.package_bytes())
    assert manifest.client_rfc.value == demo_assets.DEMO_RFC
    assert manifest.package_id == demo_assets.package_id()


def test_the_package_is_extracted_by_the_real_extractor(tmp_path: Path) -> None:
    artifacts = SafeZipExtractor(tmp_path, POLICY).extract(
        demo_assets.package_id(), demo_assets.package_bytes()
    )

    assert len(artifacts) == 2
    assert {artifact.tipo for artifact in artifacts} == {"ingreso"}
    assert demo_assets.PROJECTED_UUID in {artifact.uuid for artifact in artifacts}


# --- the two members --------------------------------------------------------


def test_the_members_are_read_and_parsed_by_the_real_adapters(tmp_path: Path) -> None:
    """No fixture path: extraction, re-read and parse are the run's own adapters."""
    artifacts = SafeZipExtractor(tmp_path, POLICY).extract(
        demo_assets.package_id(), demo_assets.package_bytes()
    )
    reader = FilesystemExtractedXmlReader(tmp_path)
    parser = SatcfdiFiscalParser()

    parsed = {
        artifact.uuid: parser.parse(reader.read(artifact), artifact.sha256)
        for artifact in artifacts
    }

    projected = parsed[demo_assets.PROJECTED_UUID]
    assert projected.version == "4.0"
    assert projected.receptor_rfc == demo_assets.DEMO_RFC
    assert projected.emisor_rfc != demo_assets.DEMO_RFC  # a received purchase (§8/rule-4-3)
    assert projected.uuid == demo_assets.PROJECTED_UUID

    quarantined = parsed[demo_assets.QUARANTINED_UUID]
    assert quarantined.version == "3.3"


def test_the_projected_concept_is_the_demos_classified_clave() -> None:
    """The concept the demo books is the one its mapping classifies (§8a/mapping-config)."""
    assert demo_assets.DEMO_CLAVE_PROD_SERV.encode() in demo_assets.read(demo_assets.CFDI_4_0)
