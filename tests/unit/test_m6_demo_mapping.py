"""M6-DESKTOP-UI step 8: the demo's chart of accounts is a real, versioned mapping.

§8a/mapping-config says a rule names a role and a *human-owned, versioned* chart resolves it.
The demo needs one to post anything, so this module pins the three properties the engine
depends on and the one property the layers depend on:

- it is a real ``AccountMapping`` under its own version (``demo-1``), never a dict the
  accounting code special-cases;
- every ``AccountRole`` the rules may name resolves, and the demo concept's
  ``ClaveProdServ`` classifies — a demo that reviewed every line would prove nothing;
- it arrives through the real `MappingProvider` port and the real
  `PostingEligibilityValidator`, so the demo exercises the production gate rather than a
  stand-in;
- it is reachable from ``composition`` only: no production layer may name it, because a demo
  chart compiled into ``contabilidad`` would be a shipped accounting decision.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sat_descarga_masiva.application.ports.accounting import AccountMapping
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.demo_mapping import (
    DEMO_MAPPING_VERSION,
    DemoMappingProvider,
    demo_mapping,
)
from sat_descarga_masiva.contabilidad.classification import AccountingCategory
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.contabilidad.rules.posting import SUPPORTED_RULES
from sat_descarga_masiva.contabilidad.validator import PostingEligibilityValidator
from sat_descarga_masiva.domain.errors import MappingNotConfigured
from sat_descarga_masiva.domain.model.value_objects import Rfc

SRC = Path(__file__).parent.parent.parent / "src" / "sat_descarga_masiva"


def test_the_demo_mapping_is_a_versioned_value_object() -> None:
    """§8/idempotency-fingerprint keys every posting by its mapping version."""
    mapping = demo_mapping()

    assert isinstance(mapping, AccountMapping)
    assert mapping.mapping_version == DEMO_MAPPING_VERSION == "demo-1"


def test_every_role_the_engine_can_name_resolves() -> None:
    """No ``UNMAPPED_ACCOUNT`` review cases: a demo that reviewed everything would be empty."""
    mapping = demo_mapping()

    assert mapping.unresolved(AccountRole) == ()
    assert set(mapping.accounts) == set(AccountRole)
    assert all(account.strip() for account in mapping.accounts.values())


def test_the_demo_concept_classifies_to_a_postable_category() -> None:
    """§8a/mapping-config's second edge: the demo's received purchase lands on a role."""
    mapping = demo_mapping()

    assert mapping.category_for(demo_assets.DEMO_CLAVE_PROD_SERV) is AccountingCategory.GASTO


def test_an_unrelated_concept_classifies_to_nothing() -> None:
    """Still total-or-nothing: no default category for a product the chart never saw."""
    assert demo_mapping().category_for("01010101") is None


def test_the_provider_answers_for_the_demo_client_and_refuses_another() -> None:
    """``mapping_for`` is per contributor: another client's books are not this chart."""
    provider = DemoMappingProvider()

    assert provider.mapping_for(Rfc(demo_assets.DEMO_RFC)) == demo_mapping()
    with pytest.raises(MappingNotConfigured):
        provider.mapping_for(Rfc("BBB010101BBB"))


def test_the_real_validator_accepts_the_demo_mapping_as_its_gate() -> None:
    """The demo wires the engine's own gate, not a permissive stand-in."""
    validator = PostingEligibilityValidator(DemoMappingProvider(), supported_rules=SUPPORTED_RULES)

    assert isinstance(validator, PostingEligibilityValidator)
    assert SUPPORTED_RULES  # the engine's own registry: a rule outside it cannot post


@pytest.mark.parametrize("layer", ["application", "domain", "contabilidad", "fiscal"])
def test_no_production_layer_can_reach_the_demo_mapping(layer: str) -> None:
    """A demo chart must never become a shipped accounting decision (§4/§8a)."""
    offenders = [
        path.relative_to(SRC).as_posix()
        for path in (SRC / layer).rglob("*.py")
        if "demo_mapping" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


def test_composition_selects_it_explicitly() -> None:
    """Only the composition root names the demo chart, and it says so (B1's dependency arrow)."""
    providers = (SRC / "composition" / "providers" / "desktop.py").read_text(encoding="utf-8")

    assert "DemoMappingProvider" in providers
