"""DownloadedQueryIndex: a period counts as downloaded only on intact, equal evidence.

A wrong "yes" would skip a period nobody has, so every doubtful file must read "no".
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from sat_descarga_masiva.application.policies.download import query_for_month, split_date_range
from sat_descarga_masiva.domain.enums.catalog import Direction
from sat_descarga_masiva.domain.model.manifest import build_manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.source import sha256_hex
from sat_descarga_masiva.domain.model.value_objects import PackageId, RequestId
from sat_descarga_masiva.infrastructure.source.downloaded_index import DownloadedQueryIndex
from sat_descarga_masiva.infrastructure.source.filesystem_sink import FilesystemSourceArtifactSink

RFC = "AAA010101AAA"


def _store(root: Path, query: DownloadQuery, content: bytes = b"paquete") -> str:
    sha = sha256_hex(content)
    manifest = build_manifest(
        sha256=sha,
        client_rfc=query.rfc_solicitante,
        service=query.service,
        direction=query.direction,
        request_id=RequestId("4e80345d-917f-40bb-a98f-4a73939353c5"),
        package_id=PackageId("pkg"),
        downloaded_at=datetime(2025, 1, 1),
        satcfdi_version="test",
        application_version="test",
        query=query,
        policy_version=1,
    )
    FilesystemSourceArtifactSink(root).store(manifest, content)
    return sha


def _query(month: int = 1, direction: Direction = Direction.RECIBIDOS) -> DownloadQuery:
    return query_for_month(year=2025, month=month, direction=direction, rfc=RFC)


def test_an_empty_or_missing_store_has_nothing(tmp_path: Path) -> None:
    assert DownloadedQueryIndex(tmp_path / "no-existe").has(_query()) is False
    (tmp_path / "raw").mkdir()
    assert DownloadedQueryIndex(tmp_path).has(_query()) is False


def test_the_same_query_is_found(tmp_path: Path) -> None:
    _store(tmp_path, _query())

    assert DownloadedQueryIndex(tmp_path).has(_query()) is True


def test_another_month_or_direction_is_not_found(tmp_path: Path) -> None:
    _store(tmp_path, _query(1, Direction.RECIBIDOS))
    index = DownloadedQueryIndex(tmp_path)

    assert index.has(_query(2, Direction.RECIBIDOS)) is False
    assert index.has(_query(1, Direction.EMITIDOS)) is False


def test_a_manifest_without_its_package_is_not_found(tmp_path: Path) -> None:
    sha = _store(tmp_path, _query())
    (tmp_path / "raw" / f"{sha}.zip").unlink()

    assert DownloadedQueryIndex(tmp_path).has(_query()) is False


def test_a_damaged_sidecar_reads_as_not_downloaded(tmp_path: Path) -> None:
    sha = _store(tmp_path, _query())
    (tmp_path / "raw" / f"{sha}.manifest.json").write_text("{ no es json", encoding="utf-8")

    assert DownloadedQueryIndex(tmp_path).has(_query()) is False


def test_a_damaged_sidecar_does_not_hide_a_good_one(tmp_path: Path) -> None:
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "0.manifest.json").write_text("[]", encoding="utf-8")
    _store(tmp_path, _query())

    assert DownloadedQueryIndex(tmp_path).has(_query()) is True


def _split_month(root: Path, query: DownloadQuery) -> list[str]:
    """Store a month the way a 5003 split leaves it: two halves, no whole-month manifest."""
    halves = split_date_range(query.date_range)
    assert halves is not None
    return [
        _store(root, replace(query, date_range=halves[0]), b"primera mitad"),
        _store(root, replace(query, date_range=halves[1]), b"segunda mitad"),
    ]


def test_a_split_month_is_unknown_until_it_is_recorded(tmp_path: Path) -> None:
    hashes = _split_month(tmp_path, _query())
    index = DownloadedQueryIndex(tmp_path)

    assert index.has(_query()) is False

    index.record(_query(), hashes)

    assert index.has(_query()) is True
    assert DownloadedQueryIndex(tmp_path).has(_query()) is True, "it survives a new launch"


def test_a_record_names_only_its_own_query(tmp_path: Path) -> None:
    index = DownloadedQueryIndex(tmp_path)
    index.record(_query(1, Direction.RECIBIDOS), _split_month(tmp_path, _query()))

    assert index.has(_query(2, Direction.RECIBIDOS)) is False
    assert index.has(_query(1, Direction.EMITIDOS)) is False


def test_a_record_stops_counting_when_any_package_is_gone(tmp_path: Path) -> None:
    hashes = _split_month(tmp_path, _query())
    index = DownloadedQueryIndex(tmp_path)
    index.record(_query(), hashes)
    (tmp_path / "raw" / f"{hashes[1]}.zip").unlink()

    assert index.has(_query()) is False


def test_a_damaged_record_reads_as_not_downloaded(tmp_path: Path) -> None:
    hashes = _split_month(tmp_path, _query())
    index = DownloadedQueryIndex(tmp_path)
    index.record(_query(), hashes)
    for marker in (tmp_path / "completed").glob("*.json"):
        marker.write_text("{ no es json", encoding="utf-8")

    assert index.has(_query()) is False


def test_recording_nothing_or_failing_to_record_never_raises(tmp_path: Path) -> None:
    index = DownloadedQueryIndex(tmp_path)
    index.record(_query(), [])
    assert not (tmp_path / "completed").exists()

    (tmp_path / "completed").write_text("un archivo, no una carpeta", encoding="utf-8")
    index.record(_query(), ["0" * 64])

    assert index.has(_query()) is False
