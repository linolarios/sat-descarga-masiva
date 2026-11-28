"""M3 step 1: review state attaches to entries too, and §8's flag set is approved (§8).

Review state is additive and orthogonal to posting state: a flag says a human must
decide, never that something posted. This file pins the vocabulary the validator
and the rules will raise, and proves the M2 values it extends are untouched —
they are persisted TEXT, so a rename would silently orphan stored facts.
"""

from datetime import datetime

from sat_descarga_masiva.contabilidad.journal import PostingState
from sat_descarga_masiva.domain.model.review import (
    ReviewFlag,
    ReviewFlagRecord,
    ReviewFlags,
    ReviewFlagType,
    ReviewSubjectKind,
)

#: M2's values, unchanged: the parser, perspective and signature producers.
M2_FLAGS = {
    "UNSUPPORTED_CURRENCY": "unsupported_currency",
    "PERSPECTIVE_MISMATCH": "perspective_mismatch",
    "PERSPECTIVE_UNDETERMINED": "perspective_undetermined",
    "CFDI_SIGNATURE": "cfdi_signature",
}

#: The M3 additions: validator refusals, rule-declared conditions, ⚠-gated paths.
M3_FLAGS = {
    "UNSUPPORTED_RULE": "unsupported_rule",
    "MISSING_SOURCE_FIELD": "missing_source_field",
    "MISSING_POSTING_IDENTITY": "missing_posting_identity",
    "UNMAPPED_ACCOUNT": "unmapped_account",
    "UNBALANCED_ENTRY": "unbalanced_entry",
    "AMBIGUOUS_FX": "ambiguous_fx",
    "INVALID_AMOUNT": "invalid_amount",
    "MISSING_REP_ORIGINAL": "missing_rep_original",
    "REP_INVARIANT_VIOLATION": "rep_invariant_violation",
    "PAYROLL_DRAFT_UNSUPPORTED": "payroll_draft_unsupported",
    "CANCELLED_AFTER_POSTING": "cancelled_after_posting",
    "RETENCION_DRAFT_UNSUPPORTED": "retencion_draft_unsupported",
    "INELIGIBLE_SOURCE_STATE": "ineligible_source_state",
    "UNKNOWN_SOURCE_STATE": "unknown_source_state",
    "IEPS_CREDITABLE_UNCONFIRMED": "ieps_creditable_unconfirmed",
    "EGRESO_IVA_EVIDENCE_MISSING": "egreso_iva_evidence_missing",
    "FX_DIFFERENCE_UNCONFIRMED": "fx_difference_unconfirmed",
    "PARTIAL_PAYMENT_REVERSAL_UNSPECIFIED": "partial_payment_reversal_unspecified",
    "EGRESO_RELATION_MISSING": "egreso_relation_missing",
    "EGRESO_MULTIPLE_ORIGINALS": "egreso_multiple_originals",
    "EGRESO_ORIGINAL_NOT_FOUND": "egreso_original_not_found",
    "EGRESO_ORIGINAL_NOT_POSTED": "egreso_original_not_posted",
    "EGRESO_EXCEEDS_ORIGINAL": "egreso_exceeds_original",
    "EGRESO_PAYMENT_HISTORY_UNAVAILABLE": "egreso_payment_history_unavailable",
    "RETENCION_IVA_ADJUSTMENT_REQUIRES_REVIEW": "retencion_iva_adjustment_requires_review",
}


def test_the_m2_flag_values_are_unchanged() -> None:
    """Persisted TEXT: renaming one would orphan every stored review fact."""
    assert {flag.name: flag.value for flag in ReviewFlagType if flag.name in M2_FLAGS} == M2_FLAGS


def test_the_m3_flags_are_the_approved_set() -> None:
    """The vocabulary only grows — and only by the approved names."""
    m3 = {flag.name: flag.value for flag in ReviewFlagType if flag.name not in M2_FLAGS}
    assert m3 == M3_FLAGS


def test_every_flag_value_is_the_lowercased_name() -> None:
    """The stored word and the code word stay the same word (§8's readability)."""
    for flag in ReviewFlagType:
        assert flag.value == flag.name.lower()


def test_a_regimen_condition_is_deferred_not_stubbed() -> None:
    """§8a: no M3 rule branches on régimen, so nothing could raise one yet."""
    assert not hasattr(ReviewFlagType, "REGIMEN_TREATMENT_UNDEFINED")


def test_an_entry_is_a_review_subject_kind() -> None:
    """§8: review state attaches to entries as well as to documents."""
    assert ReviewSubjectKind.DOCUMENT == "document"
    assert ReviewSubjectKind.JOURNAL_ENTRY == "journal_entry"
    assert [kind.name for kind in ReviewSubjectKind] == ["DOCUMENT", "JOURNAL_ENTRY"]


def test_the_new_vocabulary_round_trips_through_the_persisted_text_column() -> None:
    """`sqlite.py` rebuilds these enums from TEXT, so the stored words must resolve."""
    assert ReviewFlagType("unmapped_account") is ReviewFlagType.UNMAPPED_ACCOUNT
    assert ReviewSubjectKind("journal_entry") is ReviewSubjectKind.JOURNAL_ENTRY


def test_review_state_can_be_opened_against_a_journal_entry() -> None:
    """The entry-level form of the same additive fact: opened, not yet closed."""
    flags = ReviewFlags().with_flag(ReviewFlag(ReviewFlagType.UNMAPPED_ACCOUNT, "no mapping"))
    record = ReviewFlagRecord(
        flag_id=7,
        subject_kind=ReviewSubjectKind.JOURNAL_ENTRY,
        subject_id="fingerprint",
        flag=flags.open_flags()[0],
        occurred_at=datetime(2026, 1, 31, 12, 0),
    )
    assert record.closes_flag_id is None
    assert record.subject_kind is ReviewSubjectKind.JOURNAL_ENTRY
    assert flags.has_open(ReviewFlagType.UNMAPPED_ACCOUNT) is True


def test_a_gated_flag_is_still_only_review_state() -> None:
    """§8a ⚠: flagging never posts — the flag carries no posting authority."""
    flags = ReviewFlags().with_flag(ReviewFlag(ReviewFlagType.IEPS_CREDITABLE_UNCONFIRMED, "⚠"))
    assert flags.open_flags()[0].flag_type is ReviewFlagType.IEPS_CREDITABLE_UNCONFIRMED
    # §8: posting state is {PROPOSED, POSTED, SKIPPED} and is the validator's alone —
    # so no posting state may be spelled as a review flag.
    assert not {flag.value for flag in ReviewFlagType} & {"proposed", "posted", "skipped"}


def test_the_credit_note_blocker_is_not_a_known_payment_condition() -> None:
    """§8a/egreso-cash-basis: "the history was not read" is not "the engine knows it was
    partially paid"."""
    assert ReviewFlagType.EGRESO_PAYMENT_HISTORY_UNAVAILABLE != (
        ReviewFlagType.PARTIAL_PAYMENT_REVERSAL_UNSPECIFIED
    )
    assert ReviewFlagType.EGRESO_PAYMENT_HISTORY_UNAVAILABLE != ReviewFlagType.MISSING_REP_ORIGINAL


def test_the_retained_iva_review_flag_is_approved_and_the_narrow_one_rejected() -> None:
    """§8a/credit-note-iva-retenido-review: the review flag is approved; "the retention was
    remitted" is not a fact here."""
    assert ReviewFlagType.RETENCION_IVA_ADJUSTMENT_REQUIRES_REVIEW == (
        "retencion_iva_adjustment_requires_review"
    )
    # A deliberate rejection, not an oversight: no evidence port can prove a retention was
    # remitted, so no flag may claim it — and §8a/credit-note-iva-retenido-review states the reason
    # must say *unknown*.
    assert "retencion_iva_ya_enterada" not in {flag.value for flag in ReviewFlagType}
    assert not hasattr(ReviewFlagType, "RETENCION_IVA_YA_ENTERADA")


def test_the_posting_state_vocabulary_is_three_words() -> None:
    """§8/skipped-vs-needs-review: `NEEDS_REVIEW` is `PROPOSED` + blocking flags — never a
    posting state of its own."""
    assert {state.value for state in PostingState} == {"proposed", "posted", "skipped"}
    assert not hasattr(PostingState, "NEEDS_REVIEW")
