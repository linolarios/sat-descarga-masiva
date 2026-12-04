"""P4: the seed CLI is the supported offline way to give a taxpayer evidence (§6).

A run reads evidence from the taxpayer's own folder. A download creates it; this tool creates
the same thing from a package a person already has, so an accountant can test the workflow
without a live SAT session. It writes through the *same* ingestion a download uses — the raw
store's hash check and the extractor's guards judge the bytes — and it refuses a folder that is
not a taxpayer of this installation.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fixtures.package_builder import FIXTURES, PACKAGE_NAME
from sat_descarga_masiva.composition.seed_evidence import seed

RFC = "AAA010101AAA"
PACKAGE = FIXTURES / PACKAGE_NAME


def _folder(tmp_path: Path) -> Path:
    root = tmp_path / "datos"
    (root / RFC / "identidad").mkdir(parents=True)
    return root


def test_a_seeded_package_is_stored_and_extracted(tmp_path: Path) -> None:
    root = _folder(tmp_path)

    artifacts = seed(root, RFC, PACKAGE, period="2026-11")

    source = root / RFC / "source"
    assert artifacts >= 1
    assert list((source / "raw").glob("*.zip")), "the raw package is the authoritative evidence"
    assert list((source / "raw").glob("*.manifest.json")), "and its sidecar"
    assert list((source / "extracted").rglob("*.xml")), "the artifacts a run reads"


def test_seeding_twice_writes_one_package(tmp_path: Path) -> None:
    """The store is content-addressed, so an identical package is a no-op."""
    root = _folder(tmp_path)

    seed(root, RFC, PACKAGE)
    seed(root, RFC, PACKAGE)

    assert len(list((root / RFC / "source" / "raw").glob("*.zip"))) == 1


def test_a_package_no_manifest_can_describe_is_refused(tmp_path: Path) -> None:
    """The tool builds the manifest *from* the bytes, so this is the store's own check."""
    root = _folder(tmp_path)
    broken = tmp_path / "roto.zip"
    broken.write_bytes(b"not a zip at all")

    with pytest.raises(Exception):  # noqa: B017 - the extractor's own refusal, whatever it is
        seed(root, RFC, broken)

    assert list((root / RFC / "source" / "raw").glob("*.zip")), (
        "§6: the raw artifact is written first, and it stays"
    )


def test_a_folder_that_is_not_a_taxpayer_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    root.mkdir()

    with pytest.raises(SystemExit):
        seed(root, "CCC010101CCC", PACKAGE)
