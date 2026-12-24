"""PR 0 — the status stage: causal unblocking, freshness, throttle, and adversarial answers (§6a).

The *causal* assertion is the point: with no observation a document stays ``UNKNOWN`` (so the
validator refuses to post it), and once this stage has appended a VIGENTE snapshot the
accounting join resolves the very same document to ``VIGENTE``. A CANCELLED answer never
resolves to VIGENTE, and a missing answer leaves the previous observation in force.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from sat_descarga_masiva.application.ports.status import StatusObservation, StatusQuery
from sat_descarga_masiva.application.use_cases.execute_accounting import _with_resolved_status
from sat_descarga_masiva.application.use_cases.resolve_status import ResolveStatusUseCase
from sat_descarga_masiva.domain.errors import OperationCancelledError
from sat_descarga_masiva.domain.model.fiscal_document import (
    FiscalDocument,
    FiscalDocumentStatus,
    Impuestos,
    ParseOutcome,
)
from sat_descarga_masiva.domain.model.metadata_snapshot import MetadataSnapshot
from sat_descarga_masiva.domain.model.perspective import Perspective
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount
from sat_descarga_masiva.fiscal.projection import ProcessedDocument
from sat_descarga_masiva.infrastructure.persistence.memory import InMemoryMetadataSnapshotStore

CLIENT = Rfc("LALL850711DU2")
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
V = FiscalDocumentStatus.VIGENTE
C = FiscalDocumentStatus.CANCELLED
U = FiscalDocumentStatus.UNKNOWN


class _Clock:
    def __init__(self) -> None:
        self.current = NOW

    def now(self) -> datetime:
        return self.current


class _Sleeper:
    def __init__(self) -> None:
        self.sleeps: list[timedelta] = []

    def sleep(self, duration: timedelta) -> None:
        self.sleeps.append(duration)


class _Policy:
    """Answers per UUID from a script; ``None`` scripts a transport failure."""

    def __init__(self, answers: dict[str, FiscalDocumentStatus | None]) -> None:
        self.answers = answers
        self.asked: list[StatusQuery] = []

    def verify(self, query: StatusQuery) -> StatusObservation | None:
        self.asked.append(query)
        answer = self.answers.get(query.uuid.value)
        if answer is None:
            return None
        return StatusObservation(
            status=answer, source_hash=f"{answer.value}-evidence".ljust(64, "0")
        )


class _Progress:
    def __init__(self) -> None:
        self.reports: list[tuple[int, int]] = []

    def waiting(self, activity: object) -> None:  # pragma: no cover - unused
        pass

    def units_completed(self, progress: object) -> None:
        self.reports.append((progress.completed, progress.total))  # type: ignore[attr-defined]


def _uuid(n: int) -> Uuid:
    return Uuid(f"4e80345d-917f-40bb-a98f-{n:012d}")


def _document(n: int, *, tipo: str = "I", receptor: Rfc | None = CLIENT) -> ProcessedDocument:
    document = FiscalDocument(
        tipo=tipo,
        version="4.0",
        moneda="MXN",
        tipo_cambio=None,
        emisor_rfc=Rfc("AAA010101AAA"),
        receptor_rfc=receptor,
        conceptos=(),
        impuestos=Impuestos(),
        total=NormalizedAmount(Decimal("116.00")),
        source_hash=f"{n:064d}",
        source_uuid=_uuid(n),
    )
    return ProcessedDocument(
        outcome=ParseOutcome.PARSED, document=document, perspective=Perspective.RECIBIDO
    )


def _stage(
    policy: _Policy,
    store: InMemoryMetadataSnapshotStore,
    *,
    clock: _Clock | None = None,
    sleeper: _Sleeper | None = None,
    progress: _Progress | None = None,
    recheck_after: timedelta = timedelta(days=7),
) -> ResolveStatusUseCase:
    return ResolveStatusUseCase(
        policy=policy,
        snapshots=store,
        clock=clock or _Clock(),
        sleeper=sleeper or _Sleeper(),
        progress=progress,
        recheck_after=recheck_after,
    )


def _resolved(
    store: InMemoryMetadataSnapshotStore, processed: ProcessedDocument
) -> FiscalDocumentStatus:
    assert processed.document is not None
    return _with_resolved_status(processed.document, CLIENT, store).document.status


def test_causal_no_observation_stays_unknown_then_vigente_resolves_the_same_document() -> None:
    store = InMemoryMetadataSnapshotStore()
    document = _document(1)

    assert _resolved(store, document) is U  # nothing observed: the gate would refuse it

    result = _stage(_Policy({_uuid(1).value: V}), store).execute([document], contributor_rfc=CLIENT)

    assert result.vigente == 1
    assert _resolved(store, document) is V


def test_a_cancelled_answer_never_resolves_to_vigente() -> None:
    store = InMemoryMetadataSnapshotStore()
    document = _document(1)

    result = _stage(_Policy({_uuid(1).value: C}), store).execute([document], contributor_rfc=CLIENT)

    assert result.cancelled == 1
    assert _resolved(store, document) is C


def test_an_uncertain_answer_is_recorded_as_unknown_not_vigente() -> None:
    store = InMemoryMetadataSnapshotStore()
    document = _document(1)

    result = _stage(_Policy({_uuid(1).value: U}), store).execute([document], contributor_rfc=CLIENT)

    assert result.unknown == 1
    assert _resolved(store, document) is U


def test_no_answer_appends_nothing_and_keeps_the_latest_known_observation() -> None:
    store = InMemoryMetadataSnapshotStore()
    document = _document(1)
    clock = _Clock()
    _stage(_Policy({_uuid(1).value: V}), store, clock=clock).execute(
        [document], contributor_rfc=CLIENT
    )
    clock.current = NOW + timedelta(days=8)  # stale, so it is asked again — and the SAT is down

    result = _stage(_Policy({}), store, clock=clock).execute([document], contributor_rfc=CLIENT)

    assert result.unanswered == 1
    assert _resolved(store, document) is V  # the previous observation is never erased


def test_freshness_a_recent_vigente_is_not_asked_again_a_stale_one_is() -> None:
    store = InMemoryMetadataSnapshotStore()
    clock = _Clock()
    document = _document(1)
    policy = _Policy({_uuid(1).value: V})
    _stage(policy, store, clock=clock).execute([document], contributor_rfc=CLIENT)

    clock.current = NOW + timedelta(days=6, hours=23)
    fresh = _stage(policy, store, clock=clock).execute([document], contributor_rfc=CLIENT)
    clock.current = NOW + timedelta(days=7, minutes=1)
    stale = _stage(policy, store, clock=clock).execute([document], contributor_rfc=CLIENT)

    assert (fresh.checked, fresh.fresh) == (0, 1)
    assert (stale.checked, stale.fresh) == (1, 0)
    assert len(policy.asked) == 2


def test_the_recheck_window_is_a_parameter() -> None:
    store = InMemoryMetadataSnapshotStore()
    clock = _Clock()
    document = _document(1)
    policy = _Policy({_uuid(1).value: V})
    _stage(policy, store, clock=clock, recheck_after=timedelta(hours=1)).execute(
        [document], contributor_rfc=CLIENT
    )
    clock.current = NOW + timedelta(hours=2)

    again = _stage(policy, store, clock=clock, recheck_after=timedelta(hours=1)).execute(
        [document], contributor_rfc=CLIENT
    )

    assert again.checked == 1


def test_a_cancelled_document_is_terminal_and_an_unknown_one_is_always_asked_again() -> None:
    store = InMemoryMetadataSnapshotStore()
    store.append(
        MetadataSnapshot(
            uuid=_uuid(1), contributor_rfc=CLIENT, status=C, retrieved_at=NOW, source_hash="a" * 64
        )
    )
    store.append(
        MetadataSnapshot(
            uuid=_uuid(2), contributor_rfc=CLIENT, status=U, retrieved_at=NOW, source_hash="b" * 64
        )
    )
    policy = _Policy({_uuid(1).value: V, _uuid(2).value: V})

    result = _stage(policy, store).execute([_document(1), _document(2)], contributor_rfc=CLIENT)

    assert [query.uuid for query in policy.asked] == [_uuid(2)]
    assert (result.checked, result.fresh) == (1, 1)


def test_only_postable_documents_with_the_needed_facts_are_asked() -> None:
    store = InMemoryMetadataSnapshotStore()
    no_uuid = _document(6)
    assert no_uuid.document is not None
    no_uuid = replace(no_uuid, document=replace(no_uuid.document, source_uuid=None))
    documents = [
        _document(1, tipo="I"),
        _document(2, tipo="E"),
        _document(3, tipo="P"),
        _document(4, tipo="N"),  # payroll is SKIPPED: never needs a status
        _document(5, tipo="T"),
        no_uuid,
        _document(7, receptor=None),
        replace(_document(8), quarantine_reason="unreadable"),
    ]
    policy = _Policy({_uuid(n).value: V for n in range(1, 9)})

    _stage(policy, store).execute(documents, contributor_rfc=CLIENT)

    assert [query.uuid for query in policy.asked] == [_uuid(1), _uuid(2), _uuid(3)]


def test_a_duplicate_uuid_is_asked_once() -> None:
    store = InMemoryMetadataSnapshotStore()
    policy = _Policy({_uuid(1).value: V})

    _stage(policy, store).execute([_document(1), _document(1)], contributor_rfc=CLIENT)

    assert len(policy.asked) == 1


def test_the_query_carries_the_documents_own_facts() -> None:
    store = InMemoryMetadataSnapshotStore()
    policy = _Policy({_uuid(1).value: V})

    _stage(policy, store).execute([_document(1)], contributor_rfc=CLIENT)

    assert policy.asked == [
        StatusQuery(
            uuid=_uuid(1),
            emisor_rfc=Rfc("AAA010101AAA"),
            receptor_rfc=CLIENT,
            total=Decimal("116.00"),
        )
    ]


def test_calls_are_throttled_between_documents_and_progress_is_real() -> None:
    store = InMemoryMetadataSnapshotStore()
    sleeper = _Sleeper()
    progress = _Progress()
    policy = _Policy({_uuid(n).value: V for n in (1, 2, 3)})

    _stage(policy, store, sleeper=sleeper, progress=progress).execute(
        [_document(1), _document(2), _document(3)], contributor_rfc=CLIENT
    )

    assert sleeper.sleeps == [timedelta(milliseconds=500)] * 2  # between calls, not after the last
    assert progress.reports == [(0, 3), (1, 3), (2, 3), (3, 3)]


def test_the_snapshot_round_trips_through_the_store_and_is_idempotent() -> None:
    store = InMemoryMetadataSnapshotStore()
    document = _document(1)
    _stage(_Policy({_uuid(1).value: V}), store).execute([document], contributor_rfc=CLIENT)

    latest = store.latest_for(CLIENT, _uuid(1))

    assert latest is not None
    assert (latest.status, latest.retrieved_at, latest.contributor_rfc) == (V, NOW, CLIENT)
    assert latest.source_hash == "vigente-evidence".ljust(64, "0")


class _CancellingSleeper:
    """Stands in for ``ThreadSleeper`` after the app's close event is set."""

    def __init__(self, cancel_on_call: int) -> None:
        self.calls = 0
        self.cancel_on_call = cancel_on_call

    def sleep(self, duration: timedelta) -> None:
        self.calls += 1
        if self.calls == self.cancel_on_call:
            raise OperationCancelledError("closing")


def test_closing_during_the_stage_stops_it_and_keeps_the_snapshots_already_written() -> None:
    """Cooperative cancellation: the throttle wait is the cut point.

    Three documents, so two throttle waits. The first wait is cut short: document 1 was already
    observed and appended, documents 2 and 3 are never asked, and the error reaches the caller.
    """
    store = InMemoryMetadataSnapshotStore()
    policy = _Policy({_uuid(n).value: V for n in (1, 2, 3)})
    stage = _stage(policy, store, sleeper=_CancellingSleeper(cancel_on_call=1))  # type: ignore[arg-type]

    with pytest.raises(OperationCancelledError):
        stage.execute([_document(1), _document(2), _document(3)], contributor_rfc=CLIENT)

    assert [query.uuid for query in policy.asked] == [_uuid(1)]
    assert store.latest_for(CLIENT, _uuid(1)) is not None
    assert store.latest_for(CLIENT, _uuid(2)) is None
    assert store.latest_for(CLIENT, _uuid(3)) is None
