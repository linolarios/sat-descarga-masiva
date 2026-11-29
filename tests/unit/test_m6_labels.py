"""M6-CLI-2: canonical engine vocabulary → es-MX labels, and nothing else.

§7b: "The CLI renders canonical engine results; it does not invent a parallel
domain vocabulary." A translation table is the narrowest thing that satisfies
both halves — every key is an existing engine member, every value is display
copy, and no entry decides anything.

The properties proven here are the ones a table cannot promise by itself:

- totality in both directions: a canonical member with no label fails, and a
  label keyed on a member that no longer exists fails too;
- no vocabulary leak: a user never reads ``quota_wait`` or ``partition``;
- no invented timing: a ``5011`` answer is ``descarga pendiente``, never a reset
  hour, an ETA or a countdown (§7 — the flow does not wait in-process);
- no second state machine: labels are copy, not a posting or pipeline state.
"""

from __future__ import annotations

import re

import pytest

from sat_descarga_masiva.application.ports.progress import Activity
from sat_descarga_masiva.cli import labels
from sat_descarga_masiva.domain import errors
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.errors import AuthenticationError, SatClientError

# Words that would turn a terminal outcome into a promise about the future. §7
# forbids waiting in-process for a quota reset, so no label may imply one.
_TIMING = ("mañana", "reinicio", "reset", "esperando", "espera", "eta", "countdown", "hora")

_LABELLED_ENUMS = (
    (Activity, labels.ACTIVITY_LABELS, labels.activity_label),
    (RequestState, labels.REQUEST_STATE_LABELS, labels.request_state_label),
    (ErrorClassification, labels.OUTCOME_LABELS, labels.outcome_label),
)


def _exception_classes() -> list[type[SatClientError]]:
    """Every declared member of the technical-failure hierarchy."""
    return [
        value
        for value in vars(errors).values()
        if isinstance(value, type) and issubclass(value, SatClientError)
    ]


# --- totality, both directions ---------------------------------------------


@pytest.mark.parametrize(("vocabulary", "table", "labeller"), _LABELLED_ENUMS)
def test_the_table_is_keyed_by_exactly_the_canonical_members(vocabulary, table, labeller) -> None:
    # Redundant with the per-member test below on purpose: this direction catches a
    # label left behind by a member that was removed, which no lookup can reveal.
    assert set(table) == set(vocabulary)


@pytest.mark.parametrize(
    "member", [member for vocabulary, _, _ in _LABELLED_ENUMS for member in vocabulary]
)
def test_every_member_has_a_usable_label(member: object) -> None:
    labeller = next(labeller for vocabulary, _, labeller in _LABELLED_ENUMS if member in vocabulary)
    label = labeller(member)  # type: ignore[arg-type]
    assert label == label.strip()
    assert label


@pytest.mark.parametrize("error_class", _exception_classes(), ids=lambda cls: cls.__name__)
def test_every_technical_failure_renders_as_a_label(error_class: type[SatClientError]) -> None:
    # The hierarchy is open to new failures; none of them may reach a user blank.
    assert labels.error_label(error_class("boom"))


def test_the_nearest_labelled_ancestor_wins() -> None:
    class _SpecialAuthentication(AuthenticationError): ...

    assert labels.error_label(_SpecialAuthentication("x")) == labels.error_label(
        AuthenticationError("x")
    )


def test_an_unlabelled_failure_falls_back_to_the_base_label() -> None:
    assert labels.error_label(SatClientError("x")) == "error técnico"


def test_authentication_reads_the_same_through_either_carrier() -> None:
    # §7/download-outcome: which carrier is used (outcome vs exception) is a
    # public-contract detail, not a second concept to name twice.
    assert labels.outcome_label(ErrorClassification.AUTHENTICATION) == labels.error_label(
        AuthenticationError("x")
    )


# --- what a user actually reads --------------------------------------------


def test_a_quota_wait_is_pending_not_awaited() -> None:
    label = labels.outcome_label(ErrorClassification.QUOTA_WAIT)
    assert label == "descarga pendiente"
    assert "pendiente" in label


@pytest.mark.parametrize(("vocabulary", "table", "labeller"), _LABELLED_ENUMS)
def test_no_label_promises_a_future_moment(vocabulary, table, labeller) -> None:
    for member in vocabulary:
        label = labeller(member)
        words = re.findall(r"\w+", label.lower())
        assert [word for word in words if word in _TIMING] == [], (member, label)


@pytest.mark.parametrize(
    "member", [member for vocabulary, _, _ in _LABELLED_ENUMS for member in vocabulary]
)
def test_no_label_is_the_canonical_token(member: object) -> None:
    labeller = next(labeller for vocabulary, _, labeller in _LABELLED_ENUMS if member in vocabulary)
    label = labeller(member)  # type: ignore[arg-type]
    # "quota_wait" is machine vocabulary; a user must never be shown it.
    assert label != member.value  # type: ignore[attr-defined]
    assert "_" not in label


@pytest.mark.parametrize(
    "member", [member for vocabulary, _, _ in _LABELLED_ENUMS for member in vocabulary]
)
def test_labels_share_one_sentence_style(member: object) -> None:
    labeller = next(labeller for vocabulary, _, labeller in _LABELLED_ENUMS if member in vocabulary)
    label = labeller(member)  # type: ignore[arg-type]
    # Every label completes a "clave: valor" line, so it starts lowercase and is
    # never punctuated like a paragraph.
    assert label[0].islower()
    assert not label.endswith(".")
    assert "  " not in label
