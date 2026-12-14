"""P4: one resolver decides who the launch acts for, and says why when nobody is (§7).

The header and the five screens used to compose this answer separately — each called
``client_layout`` with its own rule — so "the same taxpayer" was a convention. These tests pin
the resolver itself: the truth table of (root, selection, folders) → context or reason, and the
two facts the callers rely on — the paths are the client's own, and a reason is a code.

Nothing here touches a store: ``ContributorProfileRepository`` is the port, and the test's own
in-memory double is the only collaborator.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sat_descarga_masiva.composition.providers.app_state import RealAppStateProvider
from sat_descarga_masiva.composition.taxpayer_context import (
    AMBIGUOUS_TAXPAYER,
    NO_ROOT_CHOSEN,
    NO_TAXPAYER,
    ROOT_UNAVAILABLE,
    STATE_UNAVAILABLE,
    TaxpayerContext,
    Unavailable,
    resolve_taxpayer,
)
from sat_descarga_masiva.domain.model.contributor import (
    ContributorProfile,
    ContributorProfileRecord,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryContributorProfileRepository,
)
from sat_descarga_masiva.infrastructure.runtime import SystemClock

A = "AAA010101AAA"
B = "BBB010101BBB"
STAMP = datetime(2026, 11, 1, tzinfo=UTC)


def _root(tmp_path: Path, *clients: str) -> Path:
    root = tmp_path / "datos"
    root.mkdir(exist_ok=True)
    for name in clients:
        (root / name / "identidad").mkdir(parents=True, exist_ok=True)
    return root


def _reason(answer: TaxpayerContext | Unavailable) -> str:
    assert isinstance(answer, Unavailable), answer
    return answer.reason


def _profile(rfc: str) -> ContributorProfileRecord:
    return ContributorProfileRecord(
        profile=ContributorProfile(
            rfc=Rfc(rfc),
            nombre="ESCUELA KEMPER URGATE",
            persona_tipo="moral",
            regimen_fiscal={"code": "601", "description": "General"},
            situacion_fiscal="activo",
        ),
        csf_hash="0" * 64,
        csf_obtained_at=STAMP,
        profile_version=1,
        recorded_at=STAMP,
    )


# --- the truth table ---------------------------------------------------------


def test_no_root_is_its_own_reason(tmp_path: Path) -> None:
    assert _reason(resolve_taxpayer(None, A)) == NO_ROOT_CHOSEN


def test_a_root_that_is_not_there_is_not_silently_skipped(tmp_path: Path) -> None:
    """A folder that was moved is a different answer from one that was never chosen."""
    assert _reason(resolve_taxpayer(tmp_path / "no-existe", A)) == ROOT_UNAVAILABLE


def test_a_root_that_is_not_a_path_is_unavailable(tmp_path: Path) -> None:
    assert _reason(resolve_taxpayer(str(tmp_path), A)) == STATE_UNAVAILABLE


def test_no_client_folder_selects_nobody(tmp_path: Path) -> None:
    assert _reason(resolve_taxpayer(_root(tmp_path), A)) == NO_TAXPAYER


def test_two_clients_and_no_selection_is_ambiguous_not_a_guess(tmp_path: Path) -> None:
    root = _root(tmp_path, A, B)

    assert _reason(resolve_taxpayer(root, None)) == AMBIGUOUS_TAXPAYER


def test_one_client_is_offered_but_not_the_client_until_selected(tmp_path: Path) -> None:
    root = _root(tmp_path, A)

    assert _reason(resolve_taxpayer(root, None)) == NO_TAXPAYER

    answer = resolve_taxpayer(root, A)

    assert isinstance(answer, TaxpayerContext)
    assert answer.rfc == Rfc(A)
    assert answer.selection_reason == "selected"


def test_an_explicit_selection_is_honoured(tmp_path: Path) -> None:
    answer = resolve_taxpayer(_root(tmp_path, A, B), B)

    assert isinstance(answer, TaxpayerContext)
    assert answer.rfc == Rfc(B)
    assert answer.selection_reason == "selected"


def test_a_stale_selection_never_falls_through_to_another_taxpayer(tmp_path: Path) -> None:
    """The difference between "this name is stale" and "act for somebody else"."""
    root = _root(tmp_path, A, B)

    assert _reason(resolve_taxpayer(root, "CCC010101CCC")) == AMBIGUOUS_TAXPAYER


def test_the_paths_are_the_clients_own(tmp_path: Path) -> None:
    root = _root(tmp_path, A)
    answer = resolve_taxpayer(root, A)

    assert isinstance(answer, TaxpayerContext)
    assert answer.paths.root == root / A
    assert answer.paths.identity == root / A / "identidad"
    assert answer.paths.source == root / A / "source"


# --- the profile is a convenience, the RFC is the identity -------------------


def test_the_profile_is_read_when_there_is_one(tmp_path: Path) -> None:
    profiles = InMemoryContributorProfileRepository()
    profiles.save(_profile(A))

    answer = resolve_taxpayer(_root(tmp_path, A), A, profiles=profiles)

    assert isinstance(answer, TaxpayerContext)
    assert answer.profile is not None
    assert answer.name == "ESCUELA KEMPER URGATE"


def test_without_a_profile_the_rfc_is_still_the_taxpayer(tmp_path: Path) -> None:
    profiles = InMemoryContributorProfileRepository()

    answer = resolve_taxpayer(_root(tmp_path, A), A, profiles=profiles)

    assert isinstance(answer, TaxpayerContext)
    assert answer.profile is None
    assert answer.name == ""


def test_a_store_that_cannot_answer_does_not_lose_the_taxpayer(tmp_path: Path) -> None:
    class _Broken(InMemoryContributorProfileRepository):
        def latest(self, client_rfc: Rfc) -> ContributorProfileRecord | None:
            raise RuntimeError("the store is gone")

    answer = resolve_taxpayer(_root(tmp_path, A), A, profiles=_Broken())

    assert isinstance(answer, TaxpayerContext)
    assert answer.profile is None


# --- both callers ask the same question --------------------------------------


def test_the_header_and_the_screens_agree(tmp_path: Path) -> None:
    """The header's read model and a screen's dispatch both go through this one call."""
    root = _root(tmp_path, A, B)
    header = RealAppStateProvider(
        profiles=InMemoryContributorProfileRepository(),
        clock=SystemClock(),
        data_root=root,
        selected=lambda: B,
    )

    state = header.app_state()
    answer = resolve_taxpayer(root, B)

    assert state.client is not None
    assert isinstance(answer, TaxpayerContext)
    assert state.client.rfc == answer.rfc.value
