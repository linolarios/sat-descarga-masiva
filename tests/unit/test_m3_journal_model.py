"""M3 step 2: the journal model — role-typed legs, a proposed entry, its identity (sec 8).

**A rule proposes; the `PostingEligibilityValidator` decides** (§8/posting-eligibility-gate).
These tests pin both halves of that sentence: what a rule *can* build (legs, totals, the
`PostingFingerprint`) and what it cannot express at all — a `POSTED` state, a leg with two sides,
a negative amount, an account number, or a mapping version.

Three of §8's invariants are structural here rather than checked later:

- a leg is one side of the entry (`debe`/`haber`) with a strictly positive
  `NormalizedAmount`, so "a credit written as a negative debit" is unrepresentable;
- `line_key` is non-empty and unique within its entry: §8/idempotency-fingerprint distinguishes the
  *lines of one entry* by it, and the empty key is reserved for the entry itself;
- `mapping_version` is an argument to the fingerprint, never a field of the entry —
  a rule targets `AccountRole`s and never sees the chart of accounts
  (§8/classification-account-role);
- `assumptions` records what a rule *presumed* rather than verified (§8/assumed-pue) as
  entry-level evidence — deliberately not a `line_key`, so promoting an assumption later cannot
  change which facts were posted (§8/idempotency-fingerprint).

What the ledger *writes down* goes through one codec (`encode_assumptions` /
`decode_assumptions`, §8/assumed-pue's persisted TEXT) and one aggregate (`JournalEntryRecord` /
`JournalLineRecord`), so the invariant that a `POSTED` entry resolves every leg
(§8/posting-eligibility-gate) belongs to the record both stores accept — not to an adapter that
could forget it.

"""

from dataclasses import FrozenInstanceError, fields
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from sat_descarga_masiva.contabilidad.journal import (
    AccountingAssumption,
    JournalEntryRecord,
    JournalLine,
    JournalLineRecord,
    LineSide,
    PostingFingerprint,
    PostingState,
    ProposedJournalEntry,
    decode_assumptions,
    encode_assumptions,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.domain.policy.money import NormalizedAmount

RFC = Rfc("AAA010101AAA")
OTHER_RFC = Rfc("BBB010101BBB")
UUID = Uuid("4e80345d-917f-40bb-a98f-4a73939353c5")
SOURCE_HASH = "a" * 64
ENTRY_DATE = date(2026, 1, 31)
RECORDED_AT = datetime(2026, 1, 31, 12, 0, tzinfo=UTC)
RULE_ID = "4.1"
RULE_VERSION = "1"
MAPPING_VERSION = "2026.01"
POLICY_VERSION = "1"


def _amount(text: str) -> NormalizedAmount:
    return NormalizedAmount(Decimal(text))


def _line(
    *,
    role: AccountRole = AccountRole.CLIENTES,
    line_key: str = "total",
    side: LineSide = LineSide.DEBE,
    amount: str = "116.00",
) -> JournalLine:
    return JournalLine(account_role=role, line_key=line_key, side=side, amount=_amount(amount))


def _entry(**overrides: object) -> ProposedJournalEntry:
    base: dict[str, object] = {
        "rule_id": RULE_ID,
        "rule_version": RULE_VERSION,
        "contributor_rfc": RFC,
        "source_uuid": UUID,
        "source_hash": SOURCE_HASH,
        "entry_date": ENTRY_DATE,
        "lines": (_line(),),
    }
    base.update(overrides)
    return ProposedJournalEntry(**base)  # type: ignore[arg-type]


# --- posting state -----------------------------------------------------------------


def test_the_posting_states_are_the_three_from_8_166() -> None:
    assert {state.value for state in PostingState} == {"proposed", "posted", "skipped"}
    # §8/posting-state-vs-review-state: `NEEDS_REVIEW` is a *review condition* ("a PROPOSED entry
    # the validator could
    # not post, or any entry carrying an open flag"), never a fourth posting state.
    assert not hasattr(PostingState, "NEEDS_REVIEW")


def test_a_rule_builds_a_proposed_entry_and_cannot_express_a_posted_one() -> None:
    """§8/posting-eligibility-gate + §8/posting-state-vs-review-state: the state is derived, so
    no rule can hand itself `POSTED`."""
    assert _entry().posting_state is PostingState.PROPOSED
    assert "posting_state" not in {field.name for field in fields(ProposedJournalEntry)}


# --- a leg is one side, one positive amount -----------------------------------------


def test_a_leg_is_one_side_of_the_entry_never_a_signed_pair() -> None:
    """The illegal state is unrepresentable: no debit and credit field to fill at once."""
    leg = _line()
    assert {field.name for field in fields(JournalLine)} == {
        "account_role",
        "line_key",
        "side",
        "amount",
    }
    assert leg.side is LineSide.DEBE
    assert leg.amount == _amount("116.00")


@pytest.mark.parametrize("amount", ("0.00", "-116.00"))
def test_a_leg_refuses_a_non_positive_amount(amount: str) -> None:
    """A leg that moves nothing is not a leg; a sign is not a second way to say 'haber'."""
    with pytest.raises(ValueError, match="positive amount"):
        _line(amount=amount)


@pytest.mark.parametrize("amount", ("NaN", "sNaN", "Infinity", "-Infinity"))
def test_a_leg_refuses_a_corrupt_amount(amount: str) -> None:
    """§8/posting-eligibility-gate + §12: a non-finite amount is a corrupt source value, not a
    posting."""
    with pytest.raises(ValueError, match="positive amount"):
        _line(amount=amount)


def test_a_leg_refuses_an_empty_line_key() -> None:
    """The empty key belongs to the entry: a leg using it would collide with
    §8/idempotency-fingerprint's key."""
    with pytest.raises(ValueError, match="line_key"):
        _line(line_key="")


def test_the_opposite_side_is_the_reversal_side() -> None:
    """§8/fx-rate-port: a compensating entry books the opposite sides of the original."""
    assert LineSide.DEBE.opposite is LineSide.HABER
    assert LineSide.HABER.opposite is LineSide.DEBE


def test_an_entry_refuses_two_legs_with_the_same_line_key() -> None:
    """§8/idempotency-fingerprint: `line_key` identifies a leg *within* its entry, so it cannot
    repeat."""
    legs = (
        _line(line_key="iva", role=AccountRole.IVA_TRASLADADO_COBRADO),
        _line(line_key="iva"),
    )
    with pytest.raises(ValueError, match="line_key"):
        _entry(lines=legs)


# --- totals and the Debe == Haber gate ----------------------------------------------


def test_totals_are_exact_decimals_per_side() -> None:
    """§8/posting-eligibility-gate's gate is arithmetic on `Decimal`, never on a float that
    'almost' balances."""
    entry = _entry(
        lines=(
            _line(line_key="subtotal", role=AccountRole.INGRESOS, amount="0.10"),
            _line(
                line_key="iva",
                role=AccountRole.IVA_TRASLADADO_NO_COBRADO,
                side=LineSide.HABER,
                amount="0.20",
            ),
        )
    )
    assert entry.debe_total() == Decimal("0.10")
    assert entry.haber_total() == Decimal("0.20")
    assert entry.is_balanced() is False


def test_an_entry_whose_sides_agree_is_balanced() -> None:
    entry = _entry(
        lines=(
            _line(line_key="total", amount="116.00"),
            _line(
                line_key="subtotal",
                role=AccountRole.INGRESOS,
                side=LineSide.HABER,
                amount="100.00",
            ),
            _line(
                line_key="iva",
                role=AccountRole.IVA_TRASLADADO_COBRADO,
                side=LineSide.HABER,
                amount="16.00",
            ),
        )
    )
    assert entry.debe_total() == entry.haber_total() == Decimal("116.00")
    assert entry.is_balanced() is True


def test_an_entry_without_legs_balances_arithmetically() -> None:
    """§8a/payroll-withholding-drafts: 4.10/4.13 propose **zero lines** — their block is the
    flag, not a total."""
    entry = _entry(lines=())
    assert entry.debe_total() == Decimal("0")
    assert entry.haber_total() == Decimal("0")
    assert entry.is_balanced() is True
    assert entry.lines == ()


def test_the_entry_keeps_its_accounting_date() -> None:
    """§8a/assumed-pue-promotion: the CFDI date drives journal dating (and 4.15's cancellation
    period)."""
    assert _entry().entry_date == date(2026, 1, 31)


# --- accounting assumptions are evidence, not identity (§8/assumed-pue) ---------------------


def test_an_entry_records_an_assumption_beside_its_lines() -> None:
    """§8/assumed-pue: `ASSUMED_PUE` is evidence about the entry — never a leg of it."""
    entry = _entry(assumptions=(AccountingAssumption.ASSUMED_PUE,))
    assert entry.assumptions == (AccountingAssumption.ASSUMED_PUE,)
    assert AccountingAssumption.ASSUMED_PUE == "assumed_pue"
    assert all("assumed_pue" not in line.line_key for line in entry.lines)


def test_an_entry_without_assumptions_presumes_nothing() -> None:
    """The default is the honest one: a rule states an assumption only when it made one."""
    assert _entry().assumptions == ()


def test_an_assumption_never_redefines_line_identity() -> None:
    """§8/idempotency-fingerprint: the key is over structural `line_key`s, so evidence semantics
    cannot move it."""
    plain = _entry(assumptions=())
    assumed = _entry(assumptions=(AccountingAssumption.ASSUMED_PUE,))
    assert plain.line_fingerprints(MAPPING_VERSION) == assumed.line_fingerprints(MAPPING_VERSION)
    assert plain.fingerprint(MAPPING_VERSION) == assumed.fingerprint(MAPPING_VERSION)


def test_an_entry_refuses_the_same_assumption_twice() -> None:
    with pytest.raises(ValueError, match="assumption"):
        _entry(assumptions=(AccountingAssumption.ASSUMED_PUE, AccountingAssumption.ASSUMED_PUE))


# --- PostingFingerprint (§8/idempotency-fingerprint)
# ----------------------------------------------------


def test_the_entry_fingerprint_carries_all_six_fields_of_8_194() -> None:
    fingerprint = _entry().fingerprint(MAPPING_VERSION)
    assert isinstance(fingerprint, PostingFingerprint)
    assert fingerprint.contributor_rfc == RFC
    assert fingerprint.source_uuid == UUID
    assert fingerprint.rule_id == RULE_ID
    assert fingerprint.rule_version == RULE_VERSION
    assert fingerprint.mapping_version == MAPPING_VERSION
    assert fingerprint.line_key == ""  # the entry itself: no line


@pytest.mark.parametrize(
    "overrides",
    (
        {"rule_id": "4.3"},
        {"rule_version": "2"},
        {"contributor_rfc": OTHER_RFC},
        {"source_uuid": Uuid("9f1a4c8b-1f8e-4a63-9c47-5d0ee93a2e11")},
    ),
)
def test_every_8_194_field_changes_the_key(overrides: dict[str, object]) -> None:
    """Each field is part of the identity — changing one is a different fact."""
    entry = _entry(**overrides)
    assert entry.fingerprint(MAPPING_VERSION).canonical() != (
        _entry().fingerprint(MAPPING_VERSION).canonical()
    )


def test_the_mapping_version_changes_the_key() -> None:
    """§8/idempotency-fingerprint: a new mapping version is a different posting fact, never a
    silent rebuild."""
    entry = _entry()
    assert entry.fingerprint("2026.02").canonical() != entry.fingerprint("2026.01").canonical()


def test_the_same_client_and_rule_reproduce_the_same_key() -> None:
    """Idempotency: re-running the rule over the same source proposes the same fact."""
    assert _entry().fingerprint(MAPPING_VERSION) == _entry().fingerprint(MAPPING_VERSION)
    assert _entry().fingerprint(MAPPING_VERSION).canonical() == (
        _entry().fingerprint(MAPPING_VERSION).canonical()
    )


def test_the_two_managed_clients_get_different_keys() -> None:
    """§8/idempotency-fingerprint: the same CFDI UUID in two clients' folders is two postings,
    not one."""
    mine = _entry(contributor_rfc=RFC)
    theirs = _entry(contributor_rfc=OTHER_RFC)
    assert mine.fingerprint(MAPPING_VERSION) != theirs.fingerprint(MAPPING_VERSION)


def test_every_line_has_its_own_key_under_the_entry_key() -> None:
    """§8/idempotency-fingerprint carries `line_key`, so identity is per leg — and never the
    entry's own key."""
    entry = _entry(
        lines=(
            _line(line_key="total"),
            _line(line_key="iva", role=AccountRole.IVA_TRASLADADO_COBRADO, side=LineSide.HABER),
        )
    )
    line_keys = [fp.line_key for fp in entry.line_fingerprints(MAPPING_VERSION)]
    assert line_keys == ["total", "iva"]
    canonical = {fp.canonical() for fp in entry.line_fingerprints(MAPPING_VERSION)}
    assert len(canonical) == 2
    assert entry.fingerprint(MAPPING_VERSION).canonical() not in canonical


def test_the_key_cannot_be_forged_across_a_field_boundary() -> None:
    """A delimiter-joined key would collide on ('4.1', 'a:b') vs ('4.1:a', 'b')."""
    left = _entry(rule_id="4.1", lines=(_line(line_key="a:b"),))
    right = _entry(rule_id="4.1:a", lines=(_line(line_key="b"),))
    assert left.line_fingerprints(MAPPING_VERSION)[0] != right.line_fingerprints(MAPPING_VERSION)[0]


def test_a_key_is_hashable_and_comparable() -> None:
    fingerprint = _entry().fingerprint(MAPPING_VERSION)
    assert len({fingerprint, _entry().fingerprint(MAPPING_VERSION)}) == 1
    assert isinstance(fingerprint.canonical(), str)


def test_an_entry_without_a_source_uuid_has_no_fingerprint() -> None:
    """§8/posting-eligibility-gate: `source_uuid` + `source_hash` are POSTED preconditions, so
    identity fails closed."""
    with pytest.raises(ValueError, match="source_uuid"):
        _entry(source_uuid=None).fingerprint(MAPPING_VERSION)


def test_the_entry_never_carries_the_mapping_version() -> None:
    """§8/classification-account-role: rules are role-typed — the mapping version arrives with
    the resolution."""
    assert "mapping_version" not in {field.name for field in fields(ProposedJournalEntry)}


# --- the persisted assumptions codec (§8/assumed-pue) ----------------------------------------


@pytest.mark.parametrize("assumption", list(AccountingAssumption))
def test_the_assumption_codec_round_trips_every_word(assumption: AccountingAssumption) -> None:
    """Whatever the vocabulary grows to, the persisted word survives it verbatim.

    Parametrised over the enum rather than over literal strings, so a second assumption
    value is covered the day it is declared — the codec's contract is the *domain's*
    vocabulary, not the one member that happens to exist today.
    """
    text = encode_assumptions((assumption,))
    assert text == f'["{assumption.value}"]'
    assert decode_assumptions(text) == (assumption,)


def test_the_codec_states_no_assumption_as_an_empty_array() -> None:
    """ "Presumed nothing" is `[]`, the domain's own value — not `null`, not an absent column."""
    assert encode_assumptions(()) == "[]"
    assert decode_assumptions("[]") == ()


def test_the_codec_is_deterministic() -> None:
    """The same evidence always serializes to the same text — it is a record, not a print."""
    assumptions = (AccountingAssumption.ASSUMED_PUE,)
    assert encode_assumptions(assumptions) == encode_assumptions(assumptions)
    assert encode_assumptions(assumptions) == '["assumed_pue"]'  # no incidental whitespace


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="empty"),
        pytest.param("assumed_pue", id="bare-word"),
        pytest.param("[assumed_pue]", id="unquoted-word"),
        pytest.param("{}", id="object-not-array"),
        pytest.param('"assumed_pue"', id="scalar-not-array"),
        pytest.param("null", id="null"),
    ],
)
def test_the_codec_refuses_anything_that_is_not_a_json_array(text: str) -> None:
    """§8/assumed-pue: the column is `[]` or an array of words — a shorter read would be a guess."""
    with pytest.raises(ValueError, match="assumptions"):
        decode_assumptions(text)


def test_the_codec_refuses_an_unknown_assumption_word() -> None:
    """An assumption this engine cannot name is not evidence it may silently drop."""
    with pytest.raises(ValueError, match="not an accounting assumption"):
        decode_assumptions('["assumed_pue", "assumed_ppd"]')


def test_the_codec_refuses_a_non_string_element() -> None:
    """A code — `1`, `true` — is not a word: §8/assumed-pue's vocabulary is the enum's, not a
    number."""
    with pytest.raises(ValueError, match="are words"):
        decode_assumptions("[1]")


def test_the_codec_refuses_the_same_assumption_twice() -> None:
    """Stating one twice adds nothing, so reading it back as two would inflate the record."""
    with pytest.raises(ValueError, match="twice"):
        decode_assumptions('["assumed_pue", "assumed_pue"]')


# --- the record a store accepts: one posting, written once (§8/posting-state-vs-review-state)
# ------------------


def _record_line(
    *,
    role: AccountRole = AccountRole.CLIENTES,
    line_key: str = "total",
    ordinal: int = 0,
    account: str | None = "105-001",
) -> JournalLineRecord:
    return JournalLineRecord(
        account_role=role,
        line_key=line_key,
        ordinal=ordinal,
        side=LineSide.DEBE,
        amount=_amount("116.00"),
        resolved_account=account,
    )


def _record(
    *,
    posting_state: PostingState = PostingState.POSTED,
    lines: tuple[JournalLineRecord, ...] | None = None,
    **overrides: object,
) -> JournalEntryRecord:
    base: dict[str, object] = {
        "entry_key": _entry().fingerprint(MAPPING_VERSION).canonical(),
        "contributor_rfc": RFC,
        "source_uuid": UUID,
        "source_hash": SOURCE_HASH,
        "rule_id": RULE_ID,
        "rule_version": RULE_VERSION,
        "mapping_version": MAPPING_VERSION,
        "policy_version": POLICY_VERSION,
        "posting_state": posting_state,
        "entry_date": ENTRY_DATE,
        "recorded_at": RECORDED_AT,
        "lines": (_record_line(),) if lines is None else lines,
    }
    base.update(overrides)
    return JournalEntryRecord(**base)  # type: ignore[arg-type]


def test_a_record_keeps_the_key_and_every_version_of_its_decision() -> None:
    """§8/idempotency-fingerprint + §8/posting-eligibility-gate: the key and the versions that
    shaped the posting travel with it."""
    record = _record(assumptions=(AccountingAssumption.ASSUMED_PUE,))
    assert record.entry_key == _entry().fingerprint(MAPPING_VERSION).canonical()
    assert (record.rule_id, record.rule_version) == (RULE_ID, RULE_VERSION)
    assert record.mapping_version == MAPPING_VERSION
    assert record.policy_version == POLICY_VERSION
    assert record.assumptions == (AccountingAssumption.ASSUMED_PUE,)
    assert record.recorded_at == RECORDED_AT


def test_a_posted_record_resolves_every_leg() -> None:
    """§8/posting-eligibility-gate + §8a/mapping-config: `POSTED` means the mapping resolved the
    entry — so no leg is NULL.

    The refusal is an *internal* contradiction, not a review case: the validator never produces
    such a decision, so building the record is already a writer bug. Refusing it here is what
    makes the rule unbypassable — both stores accept only this aggregate.

    """
    with pytest.raises(ValueError, match="resolves every leg"):
        _record(
            posting_state=PostingState.POSTED,
            lines=(_record_line(), _record_line(line_key="iva", ordinal=1, account=None)),
        )


def test_a_posted_record_needs_at_least_one_leg() -> None:
    """§8/posting-eligibility-gate: `POSTED` is "the entry it posted, with its legs" — a word
    without a fact."""
    with pytest.raises(ValueError, match="with its legs"):
        _record(posting_state=PostingState.POSTED, lines=())


def test_a_proposed_record_keeps_the_leg_it_could_not_resolve() -> None:
    """§8/posting-state-vs-review-state: a refusal is auditable evidence — the unmapped role is
    stored as ``None``.

    `None` is the *truthful* value ("no account was chosen"), and that is exactly why a `POSTED`
    record may not contain it: one field carries both "not resolved yet" and the absence of a
    resolution, and only the posting state says which one is meant.

    """
    record = _record(posting_state=PostingState.PROPOSED, lines=(_record_line(account=None),))
    assert record.lines[0].resolved_account is None


def test_a_skipped_record_carries_no_legs() -> None:
    """§8/skipped-vs-needs-review: a skip posts nothing, so a leg on it would be a posting by
    another name."""
    assert _record(posting_state=PostingState.SKIPPED, lines=()).lines == ()
    with pytest.raises(ValueError, match="carries no legs"):
        _record(posting_state=PostingState.SKIPPED)


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"entry_key": "  "}, id="blank-key"),
        pytest.param({"source_hash": ""}, id="blank-source-hash"),
        pytest.param({"rule_id": ""}, id="blank-rule-id"),
        pytest.param({"rule_version": ""}, id="blank-rule-version"),
        pytest.param({"mapping_version": ""}, id="blank-mapping-version"),
        pytest.param({"policy_version": " "}, id="blank-policy-version"),
    ],
)
def test_a_record_refuses_a_blank_identity_field(overrides: dict[str, object]) -> None:
    """§8/posting-eligibility-gate + §8/idempotency-fingerprint: the key and the versions that
    shaped it are not optional prose."""
    with pytest.raises(ValueError):
        _record(**overrides)


def test_a_record_refuses_two_legs_at_one_position_or_under_one_key() -> None:
    """A leg is identified by its `line_key` (§8/idempotency-fingerprint) and sits at exactly
    one position."""
    with pytest.raises(ValueError, match="line_key"):
        _record(lines=(_record_line(), _record_line(ordinal=1)))
    with pytest.raises(ValueError, match="one position"):
        _record(lines=(_record_line(), _record_line(line_key="iva")))


def test_a_record_refuses_the_same_assumption_twice() -> None:
    """As on the entry: stating one assumption twice adds nothing (§8/assumed-pue)."""
    with pytest.raises(ValueError, match="twice"):
        _record(assumptions=(AccountingAssumption.ASSUMED_PUE,) * 2)


@pytest.mark.parametrize(
    "line_kwargs",
    [
        pytest.param({"line_key": ""}, id="empty-key"),
        pytest.param({"ordinal": -1}, id="negative-ordinal"),
        pytest.param({"account": "  "}, id="blank-account"),
    ],
)
def test_a_record_line_refuses_an_impossible_leg(line_kwargs: dict[str, object]) -> None:
    """A blank account is not a resolution: §8a/mapping-config answers with an account or with
    `None`."""
    with pytest.raises(ValueError):
        _record_line(**line_kwargs)


def test_the_record_is_frozen_because_a_posting_is_written_once() -> None:
    """§8/posting-state-vs-review-state: an assigned posting state is not a field anyone may
    assign again."""
    record = _record()
    with pytest.raises(FrozenInstanceError):
        record.posting_state = PostingState.PROPOSED  # type: ignore[misc]
