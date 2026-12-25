"""The chart-of-accounts *draft*: what the ``[A]`` screen authors (§10a).

A draft is the editable form of one client's ``<RFC>.yaml``: every `AccountRole` once, each with
an account number or blank, plus the ``ClaveProdServ → AccountingCategory`` table, under one
``mapping_version``. It differs from `AccountMapping` on one point only: a draft may hold blank
accounts (a role still awaiting its human), whereas an `AccountMapping` never does. The
provider drops the blanks before it builds a mapping, so the "no blank account" invariant of
`AccountMapping` stays intact.

Everything here is pure — no I/O, no YAML, no numbers (§10a/generate):

- `generate_skeleton` lists every role and assigns **no** account number (Prime directive);
- `build_draft` validates raw submitted or parsed text and refuses what §10a/validation lists;
- `content_hash` fingerprints the content (never the version) so a save can tell whether
  anything changed;
- `next_version` is §10a/versioning's rule: an opaque, monotonic integer token.

"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from sat_descarga_masiva.contabilidad.classification import AccountingCategory
from sat_descarga_masiva.contabilidad.roles import AccountRole

__all__ = [
    "CLAVE_PATTERN",
    "SEED_VERSION",
    "ChartDraft",
    "DraftFault",
    "InvalidChartDraft",
    "build_draft",
    "content_hash",
    "generate_skeleton",
    "highest_integer_version",
    "next_version",
    "unassigned_roles",
]

#: The version a skeleton is seeded with (§10a/versioning). The persisted file, not this seed,
#: is authoritative for progression: `next_version` decides what a save actually writes.
SEED_VERSION: Final[str] = "1"

#: A ``ClaveProdServ`` is an 8-digit catalog code.
CLAVE_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d{8}$")


@dataclass(frozen=True)
class DraftFault:
    """One refused entry: the field it concerns and a reason code, never a sentence."""

    field: str
    reason: str


class InvalidChartDraft(ValueError):
    """A draft that §10a/validation refuses, with every fault found (not just the first)."""

    def __init__(self, faults: Iterable[DraftFault]) -> None:
        self.faults: tuple[DraftFault, ...] = tuple(faults)
        super().__init__("; ".join(f"{fault.field}: {fault.reason}" for fault in self.faults))


@dataclass(frozen=True)
class ChartDraft:
    """One client's chart as authored: every role once, in `AccountRole` order.

    ``accounts`` holds a stripped account number, or ``""`` for a role still unassigned.
    ``classification`` maps an 8-digit clave to its category and is sorted by clave, so two
    equivalent drafts serialize to the same bytes (§10a/determinism).
    """

    mapping_version: str
    accounts: Mapping[AccountRole, str]
    classification: Mapping[str, AccountingCategory]


def generate_skeleton() -> ChartDraft:
    """A role-complete draft with no account number and no classification (§10a/generate).

    The role set is read from the enum itself, so a role added to the rules appears here with no
    further change — the guard §10a/guard asserts.
    """
    return ChartDraft(
        mapping_version=SEED_VERSION,
        accounts={role: "" for role in AccountRole},
        classification={},
    )


def build_draft(
    *,
    mapping_version: str,
    accounts: Mapping[str, object],
    classification: Mapping[str, object],
) -> ChartDraft:
    """Validate raw ``accounts``/``classification`` text into a draft, or `InvalidChartDraft`.

    Refused (§10a/validation): a role outside `AccountRole`, an account that is not text, a
    clave that is not 8 digits, a category outside `AccountingCategory`. Accepted: a blank or
    whitespace-only account, which means *unassigned*. A role the input omits is unassigned too,
    so the result always lists every role. Every fault is reported together.
    """
    faults: list[DraftFault] = []
    if not mapping_version.strip():
        faults.append(DraftFault("mapping_version", "version_missing"))

    assigned: dict[AccountRole, str] = {}
    for name, value in accounts.items():
        try:
            role = AccountRole(name)
        except ValueError:
            faults.append(DraftFault(f"cuenta.{name}", "unknown_role"))
            continue
        if value is None:
            assigned[role] = ""
        elif isinstance(value, str):
            assigned[role] = value.strip()
        else:
            faults.append(DraftFault(f"cuenta.{name}", "not_text"))

    classified: dict[str, AccountingCategory] = {}
    for clave, category in classification.items():
        if not CLAVE_PATTERN.match(clave):
            faults.append(DraftFault(f"clave.{clave}", "malformed_clave"))
            continue
        try:
            if not isinstance(category, str):
                raise ValueError(category)  # noqa: TRY004 - one fault code for any bad category
            classified[clave] = AccountingCategory(category)
        except ValueError:
            faults.append(DraftFault(f"clave.{clave}", "unknown_category"))

    if faults:
        raise InvalidChartDraft(faults)
    return ChartDraft(
        mapping_version=mapping_version.strip(),
        accounts={role: assigned.get(role, "") for role in AccountRole},
        classification=dict(sorted(classified.items())),
    )


def unassigned_roles(draft: ChartDraft) -> tuple[AccountRole, ...]:
    """The roles with no account yet, in `AccountRole` order."""
    return tuple(role for role in AccountRole if not draft.accounts.get(role, "").strip())


def content_hash(draft: ChartDraft) -> str:
    """A fingerprint of the draft's content, independent of its ``mapping_version``.

    Both tables count (§10a/versioning: "across both tables"). The text hashed is the canonical
    order — roles in enum order, claves sorted — so insertion order never changes the hash.
    """
    lines = [f"cuenta|{role.value}|{draft.accounts.get(role, '').strip()}" for role in AccountRole]
    lines.extend(
        f"clave|{clave}|{category.value}"
        for clave, category in sorted(draft.classification.items())
    )
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _integer_of(version: str | None) -> int:
    """The integer a version token is, or ``0`` for ``None`` and any non-integer legacy token."""
    if version is not None and version.strip().isascii() and version.strip().isdigit():
        return int(version.strip())
    return 0


def highest_integer_version(versions: Iterable[str]) -> int:
    """The largest integer among ``versions``; non-integer tokens (``"2026.01"``) count as 0."""
    return max((_integer_of(version) for version in versions), default=0)


def next_version(*, saved_version: str | None, journal_highest: int, changed: bool) -> str:
    """The ``mapping_version`` a save writes (§10a/versioning, decision D4).

    - nothing changed and a file exists: the saved version, untouched (a no-op);
    - otherwise: ``max(saved integer version, highest integer in the journal) + 1``, so a version
      already booked on a ``POSTED`` entry is never reused. A non-integer saved version counts as
      0; a client with no file and no journal gets ``"1"``.
    """
    if saved_version is not None and not changed:
        return saved_version
    return str(max(_integer_of(saved_version), journal_highest) + 1)
