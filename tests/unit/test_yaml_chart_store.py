"""§10a: the chart-draft store — atomic writes, deterministic bytes, version idempotence, and
adversarial files.

The round trip goes through the **real** `YamlMappingProvider` (what Process reads), so a draft
that the store writes but the engine cannot read would fail here.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sat_descarga_masiva.application.chart_draft import (
    ChartDraft,
    build_draft,
    content_hash,
    generate_skeleton,
)
from sat_descarga_masiva.contabilidad.classification import AccountingCategory
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.errors import InvalidMapping
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.mapping.yaml_chart_store import (
    YamlChartDraftStore,
    serialize_draft,
)
from sat_descarga_masiva.infrastructure.mapping.yaml_mapping import YamlMappingProvider

_RFC = Rfc("AAA010101AAA")


def _draft(accounts: dict[str, str], classification: dict[str, str] | None = None) -> ChartDraft:
    return build_draft(
        mapping_version="ignored", accounts=accounts, classification=classification or {}
    )


def test_generate_writes_every_role_blank_and_the_engine_loads_it(tmp_path: Path) -> None:
    store = YamlChartDraftStore(tmp_path)
    saved = store.save(_RFC, generate_skeleton(), journal_highest=0)
    assert saved.mapping_version == "1"
    text = (tmp_path / f"{_RFC.value}.yaml").read_text(encoding="utf-8")
    for role in AccountRole:  # every role appears, with an empty value
        assert f'  {role.value}: ""\n' in text
    mapping = YamlMappingProvider(tmp_path).mapping_for(_RFC)  # a skeleton is a loadable chart
    assert mapping.accounts == {}
    assert all(mapping.resolve(role) is None for role in AccountRole)


def test_equivalent_drafts_serialize_to_identical_bytes() -> None:
    first = _draft(
        {"ingresos": "401", "gasto": "601"}, {"84111506": "gasto", "01010101": "inventario"}
    )
    second = _draft(
        {"gasto": " 601 ", "ingresos": "401"}, {"01010101": "inventario", "84111506": "gasto"}
    )
    assert serialize_draft(first) == serialize_draft(second)


def test_what_is_authored_is_what_the_engine_resolves(tmp_path: Path) -> None:
    store = YamlChartDraftStore(tmp_path)
    store.save(
        _RFC,
        _draft(
            {"ingresos": "401-001", "gasto": "601-001"},
            {"84121500": "gasto", "53131600": "inventario"},
        ),
        journal_highest=0,
    )
    mapping = YamlMappingProvider(tmp_path).mapping_for(_RFC)
    assert mapping.resolve(AccountRole.INGRESOS) == "401-001"
    assert mapping.resolve(AccountRole.GASTO) == "601-001"
    assert mapping.resolve(AccountRole.CLIENTES) is None  # blank stays unmapped
    assert mapping.classification == {
        "84121500": AccountingCategory.GASTO,
        "53131600": AccountingCategory.INVENTARIO,
    }


def test_an_unchanged_save_neither_rewrites_the_file_nor_moves_the_version(tmp_path: Path) -> None:
    store = YamlChartDraftStore(tmp_path)
    draft = _draft({"ingresos": "401"})
    first = store.save(_RFC, draft, journal_highest=0)
    path = tmp_path / f"{_RFC.value}.yaml"
    before = path.read_bytes()
    os.utime(path, (1, 1))
    again = store.save(_RFC, draft, journal_highest=0)
    assert again.mapping_version == first.mapping_version == "1"
    assert path.read_bytes() == before
    assert path.stat().st_mtime == 1  # not even touched


def test_a_content_change_bumps_the_version_exactly_once(tmp_path: Path) -> None:
    store = YamlChartDraftStore(tmp_path)
    store.save(_RFC, _draft({"ingresos": "401"}), journal_highest=0)
    changed = store.save(_RFC, _draft({"ingresos": "402"}), journal_highest=0)
    assert changed.mapping_version == "2"
    assert store.save(_RFC, _draft({"ingresos": "402"}), journal_highest=0).mapping_version == "2"
    classified = store.save(
        _RFC, _draft({"ingresos": "402"}, {"84121500": "gasto"}), journal_highest=0
    )
    assert classified.mapping_version == "3"  # the classification table counts too


def test_the_journal_can_push_the_version_past_the_file(tmp_path: Path) -> None:
    """A version already booked on a POSTED entry is never reused (decision D4)."""
    store = YamlChartDraftStore(tmp_path)
    store.save(_RFC, _draft({"ingresos": "401"}), journal_highest=0)
    assert store.save(_RFC, _draft({"ingresos": "402"}), journal_highest=6).mapping_version == "7"


def test_a_legacy_dated_version_restarts_the_integer_scheme(tmp_path: Path) -> None:
    (tmp_path / f"{_RFC.value}.yaml").write_text(
        "mapping_version: '2026.01'\naccounts:\n  ingresos: '401'\n", encoding="utf-8"
    )
    saved = YamlChartDraftStore(tmp_path).save(_RFC, _draft({"ingresos": "402"}), journal_highest=0)
    assert saved.mapping_version == "1"


def test_a_failed_write_leaves_the_saved_file_and_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = YamlChartDraftStore(tmp_path)
    store.save(_RFC, _draft({"ingresos": "401"}), journal_highest=0)
    path = tmp_path / f"{_RFC.value}.yaml"
    before = path.read_bytes()

    def explode(source: str, target: str) -> None:
        raise OSError("disk full")

    # a nested context: a bare ``monkeypatch.undo()`` would also revert the autouse fixture that
    # keeps launch directories hermetic, and the leak guard would then scan the real /tmp
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", explode)
        with pytest.raises(OSError, match="disk full"):
            store.save(_RFC, _draft({"ingresos": "999"}), journal_highest=0)

    assert path.read_bytes() == before  # the previous chart, untouched
    assert store.load(_RFC) is not None
    assert store.load(_RFC).mapping_version == "1"  # type: ignore[union-attr]
    assert sorted(entry.name for entry in tmp_path.iterdir()) == [path.name]  # no temp file left


# --- adversarial files: reject loudly, never clobber the good file ----------------------------

_HEAD = "mapping_version: '1'\n"
_BAD_FILES = {
    "unknown role": _HEAD + "accounts:\n  ingreso: '401'\n",
    "non-string account": _HEAD + "accounts:\n  ingresos: 401\n",
    "list as account": _HEAD + "accounts:\n  ingresos: ['401']\n",
    "malformed clave": _HEAD + "accounts: {}\nclassification:\n  '123': gasto\n",
    "unknown category": _HEAD + "accounts: {}\nclassification:\n  '84111506': capital\n",
    "non-text category": _HEAD + "accounts: {}\nclassification:\n  '84111506': 5\n",
    "duplicate account key": _HEAD + "accounts:\n  ingresos: '401'\n  ingresos: '402'\n",
    "duplicate classification key": _HEAD
    + "accounts: {}\nclassification:\n  '84111506': gasto\n  '84111506': inventario\n",
    "truncated": _HEAD + "accounts:\n  ingresos: '40",
    "not a mapping": "- ingresos\n",
    "no version": "accounts:\n  ingresos: '401'\n",
}


@pytest.mark.parametrize("name", sorted(_BAD_FILES))
def test_a_corrupt_chart_is_rejected_by_store_and_engine_alike(tmp_path: Path, name: str) -> None:
    path = tmp_path / f"{_RFC.value}.yaml"
    path.write_text(_BAD_FILES[name], encoding="utf-8")
    with pytest.raises(InvalidMapping):
        YamlChartDraftStore(tmp_path).load(_RFC)
    with pytest.raises(InvalidMapping):
        YamlMappingProvider(tmp_path).mapping_for(_RFC)
    assert path.read_text(encoding="utf-8") == _BAD_FILES[name]  # reading never rewrites


def test_saving_over_a_corrupt_file_refuses_rather_than_silently_replacing_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / f"{_RFC.value}.yaml"
    path.write_text(_BAD_FILES["truncated"], encoding="utf-8")
    with pytest.raises(InvalidMapping):
        YamlChartDraftStore(tmp_path).save(_RFC, _draft({"ingresos": "401"}), journal_highest=0)
    assert path.read_text(encoding="utf-8") == _BAD_FILES["truncated"]


def test_a_client_with_no_file_has_no_draft(tmp_path: Path) -> None:
    assert YamlChartDraftStore(tmp_path).load(_RFC) is None


# --- properties -----------------------------------------------------------------------------

_ACCOUNT = st.text(alphabet="0123456789- ", max_size=10)
_ACCOUNTS = st.dictionaries(st.sampled_from([role.value for role in AccountRole]), _ACCOUNT)
_CLASSIFICATION = st.dictionaries(
    st.from_regex(r"\d{8}", fullmatch=True),
    st.sampled_from([category.value for category in AccountingCategory]),
    max_size=6,
)


@settings(max_examples=60, deadline=None)
@given(_ACCOUNTS, _CLASSIFICATION, _ACCOUNTS, _CLASSIFICATION)
def test_save_load_round_trips_and_the_version_moves_iff_the_content_does(
    accounts_a: dict[str, str],
    classification_a: dict[str, str],
    accounts_b: dict[str, str],
    classification_b: dict[str, str],
) -> None:
    with tempfile.TemporaryDirectory() as directory:
        store = YamlChartDraftStore(directory)
        first_draft = _draft(accounts_a, classification_a)
        first = store.save(_RFC, first_draft, journal_highest=0)

        # round trip: the file says exactly what was entered; blanks resolve to None
        loaded = store.load(_RFC)
        assert loaded == first
        mapping = YamlMappingProvider(directory).mapping_for(_RFC)
        for role in AccountRole:
            expected = first_draft.accounts[role]
            assert mapping.resolve(role) == (expected or None)
        assert {clave: cat for clave, cat in mapping.classification.items()} == dict(
            first_draft.classification
        )

        second_draft = _draft(accounts_b, classification_b)
        second = store.save(_RFC, second_draft, journal_highest=0)
        moved = second.mapping_version != first.mapping_version
        assert moved == (content_hash(first_draft) != content_hash(second_draft))
        if moved:
            assert int(second.mapping_version) == int(first.mapping_version) + 1
