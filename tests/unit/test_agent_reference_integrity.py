"""AGENT.md stable clause references — integrity checks (§12; AGENT.md §14).

Clause citations are `§<section>/<semantic-id>` (e.g. the posting gate), never
line numbers: a line number rots the moment prose is edited, and this check
exists so that rot cannot come back silently.

Three properties, each proven rather than assumed:

- every citation used anywhere in the repository resolves to a marker that
  actually exists in ``AGENT.md``;
- no clause id is defined twice (an id must name exactly one clause);
- no fragile numeric citation (``§N:<line>``) survives.

The scanners below are behaviours in their own right — the same stance the
boundary guards take — so they are unit-tested against small fixtures instead of
being trusted, and only then applied to the repository. This module is excluded
from the repository scan because it deliberately contains the fragile syntax it
forbids.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_AGENT = _ROOT / "AGENT.md"
_SELF = Path(__file__).resolve()

_MARKER = re.compile(r"\[(§\d+[ab]?/[a-z0-9-]+)\]")
_REFERENCE = re.compile(r"§\d+[ab]?/[a-z0-9-]+")
_NUMERIC = re.compile(r"§\d+[ab]?:[0-9]+(?:[ ]*[–/-][ ]*(?:§\d+[ab]?:)?[0-9]+)*")


def clause_ids(text: str) -> tuple[str, ...]:
    """The clause ids *defined* by ``text``, in first-appearance order."""
    return tuple(dict.fromkeys(_MARKER.findall(text)))


def duplicate_ids(text: str) -> tuple[str, ...]:
    """Ids defined more than once — each must name exactly one clause."""
    seen: set[str] = set()
    repeated: list[str] = []
    for clause_id in _MARKER.findall(text):
        if clause_id in seen and clause_id not in repeated:
            repeated.append(clause_id)
        seen.add(clause_id)
    return tuple(repeated)


def usages(text: str) -> tuple[str, ...]:
    """Citations *used* by ``text``; a marker itself is a definition, not a use."""
    return tuple(_REFERENCE.findall(_MARKER.sub("", text)))


def unresolved(text: str) -> tuple[str, ...]:
    """Usages in ``text`` with no matching marker in the same ``text``."""
    defined = set(clause_ids(text))
    return tuple(dict.fromkeys(u for u in usages(text) if u not in defined))


def numeric_citations(text: str) -> tuple[str, ...]:
    """Fragile ``§N:<line>`` citations, chains and ranges included."""
    return tuple(_NUMERIC.findall(text))


@dataclass(frozen=True)
class Offence:
    path: str
    citation: str

    def __str__(self) -> str:  # pragma: no cover - failure message only
        return f"{self.path}: {self.citation}"


def _scanned_files() -> tuple[Path, ...]:
    files: list[Path] = [_AGENT]
    for name in ("src", "tests"):
        base = _ROOT / name
        files += [
            p
            for p in sorted(base.rglob("*.py"))
            if "__pycache__" not in p.parts and p.resolve() != _SELF
        ]
    return tuple(files)


def _relative(path: Path) -> str:
    return str(path.relative_to(_ROOT))


class TestScannerBehaviour:
    """The scanners, applied to fixtures — a silent scanner must fail here."""

    def test_marker_defines_its_clause(self) -> None:
        assert clause_ids("[§8/gate] **A rule proposes.**") == ("§8/gate",)

    def test_marker_is_not_counted_as_a_usage(self) -> None:
        assert usages("[§8/gate] **A rule proposes.**") == ()

    def test_prose_usage_is_found(self) -> None:
        assert usages("[§8/gate] see §8/gate and §8a/mapping.") == ("§8/gate", "§8a/mapping")

    def test_usage_without_marker_is_unresolved(self) -> None:
        assert unresolved("[§8/gate] see §8/gate and §8/gone") == ("§8/gone",)

    def test_duplicate_definition_is_reported(self) -> None:
        assert duplicate_ids("[§8/gate] one [§8/gate] two") == ("§8/gate",)

    def test_distinct_definitions_are_not_duplicates(self) -> None:
        assert duplicate_ids("[§8/gate] [§8/mapping]") == ()

    def test_numeric_citations_are_reported(self) -> None:
        for fragile in ("§8:159", "§8a:226–232", "§8:158/159", "§8:177-189", "§8a:209/§8:194"):
            assert numeric_citations(f"cite {fragile} here") == (fragile,)

    def test_section_only_references_are_ignored(self) -> None:
        text = "per §4 #6, §2 #2, §10 and §12"
        assert numeric_citations(text) == ()
        assert usages(text) == ()

    def test_empty_text_is_harmless(self) -> None:
        assert clause_ids("") == ()
        assert usages("") == ()
        assert unresolved("") == ()
        assert numeric_citations("") == ()


class TestAgentDocument:
    """``AGENT.md`` is self-consistent: ids unique, citations resolvable."""

    def test_clause_ids_are_unique(self) -> None:
        text = _AGENT.read_text(encoding="utf-8")
        assert duplicate_ids(text) == ()

    def test_agent_prose_citations_resolve(self) -> None:
        text = _AGENT.read_text(encoding="utf-8")
        assert unresolved(text) == ()

    def test_no_numeric_citations_remain(self) -> None:
        assert numeric_citations(_AGENT.read_text(encoding="utf-8")) == ()


class TestRepositoryReferences:
    """Every citation in ``src/`` and ``tests/`` resolves inside ``AGENT.md``."""

    def test_every_repository_citation_resolves(self) -> None:
        defined = set(clause_ids(_AGENT.read_text(encoding="utf-8")))
        missing: list[Offence] = []
        for path in _scanned_files():
            for citation in usages(path.read_text(encoding="utf-8")):
                if citation not in defined:
                    missing.append(Offence(_relative(path), citation))
        assert missing == []

    def test_no_numeric_citations_remain_in_repository(self) -> None:
        offenders: list[Offence] = []
        for path in _scanned_files():
            for citation in numeric_citations(path.read_text(encoding="utf-8")):
                offenders.append(Offence(_relative(path), citation))
        assert offenders == []
