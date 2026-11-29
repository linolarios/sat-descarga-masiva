"""CLI-4A: `infrastructure/client_layout.py` — the data root is the only address (§7).

The CLI never holds a path it concatenated itself: a client is a *name* that the
layout resolves under the configured data root, so a name can never escape it
(``..``, a separator, an absolute path, a symlinked client folder). The identity
pair is paired **by stem**, so ``<RFC>.cer`` and ``<RFC>.key`` belong together
even when other files sit beside them.
"""

import pytest

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.infrastructure.client_layout import (
    ClientPaths,
    client_paths,
    discover_clients,
    resolve_client,
    resolve_fiel_pair,
)

RFC = "AAA010101AAA"


def _client(root, name: str = RFC):
    identity = root / name / "identidad"
    identity.mkdir(parents=True)
    return root / name


def test_client_paths_derive_the_layout_from_the_data_root(tmp_path) -> None:
    paths = client_paths(tmp_path, RFC)

    assert isinstance(paths, ClientPaths)
    assert paths.root == tmp_path / RFC
    assert paths.identity == tmp_path / RFC / "identidad"
    assert paths.source == tmp_path / RFC / "source"


def test_discovery_lists_client_directories_in_a_stable_order(tmp_path) -> None:
    (tmp_path / "ZZZ010101ZZZ").mkdir()
    (tmp_path / RFC).mkdir()
    (tmp_path / "nota.txt").write_text("no es un cliente")
    (tmp_path / ".oculto").mkdir()

    assert discover_clients(tmp_path) == (RFC, "ZZZ010101ZZZ")


def test_an_empty_data_root_discovers_no_clients(tmp_path) -> None:
    assert discover_clients(tmp_path) == ()
    assert discover_clients(tmp_path / "does-not-exist") == ()


def test_resolve_client_accepts_a_discovered_client(tmp_path) -> None:
    _client(tmp_path)

    assert resolve_client(tmp_path, RFC) == client_paths(tmp_path, RFC)


def test_resolve_client_rejects_an_unknown_client(tmp_path) -> None:
    _client(tmp_path)

    with pytest.raises(SetupError) as caught:
        resolve_client(tmp_path, "BBB020202BBB")

    assert caught.value.problem is SetupProblem.CLIENT_NOT_FOUND


@pytest.mark.parametrize("name", ["", ".", "..", "../fuera", "a/b", "a\\b"])
def test_a_client_name_can_never_escape_the_data_root(tmp_path, name: str) -> None:
    with pytest.raises(SetupError) as caught:
        client_paths(tmp_path, name)

    assert caught.value.problem is SetupProblem.CLIENT_NOT_FOUND


def test_a_symlinked_client_pointing_outside_the_data_root_is_not_a_client(tmp_path) -> None:
    outside = tmp_path.parent / "outside-client"
    outside.mkdir()
    (tmp_path / RFC).symlink_to(outside, target_is_directory=True)

    assert discover_clients(tmp_path) == ()
    with pytest.raises(SetupError):
        resolve_client(tmp_path, RFC)


def test_the_fiel_pair_is_resolved_by_shared_stem(tmp_path) -> None:
    root = _client(tmp_path)
    (root / "identidad" / f"{RFC}.cer").write_bytes(b"cer")
    (root / "identidad" / f"{RFC}.key").write_bytes(b"key")
    (root / "identidad" / "constancia_situacion_fiscal.pdf").write_bytes(b"pdf")

    cer, key = resolve_fiel_pair(client_paths(tmp_path, RFC))

    assert cer == root / "identidad" / f"{RFC}.cer"
    assert key == root / "identidad" / f"{RFC}.key"


def test_the_fiel_pair_ignores_case_and_foreign_stems(tmp_path) -> None:
    root = _client(tmp_path)
    (root / "identidad" / f"{RFC}.CER").write_bytes(b"cer")
    (root / "identidad" / f"{RFC}.KEY").write_bytes(b"key")
    (root / "identidad" / "otro.cer").write_bytes(b"cer")

    cer, key = resolve_fiel_pair(client_paths(tmp_path, RFC))

    assert cer.name == f"{RFC}.CER"
    assert key.name == f"{RFC}.KEY"


def test_a_missing_certificate_is_a_setup_problem(tmp_path) -> None:
    root = _client(tmp_path)
    (root / "identidad" / f"{RFC}.key").write_bytes(b"key")

    with pytest.raises(SetupError) as caught:
        resolve_fiel_pair(client_paths(tmp_path, RFC))

    assert caught.value.problem is SetupProblem.MISSING_CERTIFICATE
    assert "*.cer" in caught.value.detail


def test_a_missing_private_key_is_a_setup_problem(tmp_path) -> None:
    root = _client(tmp_path)
    (root / "identidad" / f"{RFC}.cer").write_bytes(b"cer")

    with pytest.raises(SetupError) as caught:
        resolve_fiel_pair(client_paths(tmp_path, RFC))

    assert caught.value.problem is SetupProblem.MISSING_PRIVATE_KEY
    assert f"{RFC}.key" in caught.value.detail


def test_a_missing_identity_folder_is_a_setup_problem(tmp_path) -> None:
    (tmp_path / RFC).mkdir()

    with pytest.raises(SetupError) as caught:
        resolve_fiel_pair(client_paths(tmp_path, RFC))

    assert caught.value.problem is SetupProblem.MISSING_CERTIFICATE
    assert "identidad/" in caught.value.detail


def test_an_orphan_pair_names_the_side_that_is_missing(tmp_path) -> None:
    # A complete pair must exist; two disjoint halves are not one.
    root = _client(tmp_path)
    (root / "identidad" / "AAA010101AAA.cer").write_bytes(b"cer")
    (root / "identidad" / "BBB020202BBB.key").write_bytes(b"key")

    with pytest.raises(SetupError) as caught:
        resolve_fiel_pair(client_paths(tmp_path, RFC))

    assert caught.value.problem is SetupProblem.MISSING_PRIVATE_KEY
    assert "AAA010101AAA.key" in caught.value.detail


def test_two_complete_pairs_are_ambiguous_and_never_guessed(tmp_path) -> None:
    root = _client(tmp_path)
    for stem in ("AAA010101AAA", "BBB020202BBB"):
        (root / "identidad" / f"{stem}.cer").write_bytes(b"cer")
        (root / "identidad" / f"{stem}.key").write_bytes(b"key")

    with pytest.raises(SetupError) as caught:
        resolve_fiel_pair(client_paths(tmp_path, RFC))

    assert caught.value.problem is SetupProblem.AMBIGUOUS_IDENTITY
