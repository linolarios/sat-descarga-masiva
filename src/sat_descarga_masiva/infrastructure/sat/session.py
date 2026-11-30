"""The SAT session: where a validated FIEL becomes one gateway over one `SAT` (§5, §7).

`SatcfdiGateway` is an anti-corruption layer, but *something* has to build the
`satcfdi` object it wraps — and that something cannot be `cli/`, which may not import
`satcfdi` at all. This module is that seam, and it is deliberately blind:

- it takes the **already validated** :class:`ResolvedFiel` from CLI-4C, so the
  certificate's RFC, its validity window and the password have all been proven
  before a session can exist. An expired or foreign certificate cannot reach SAT
  through this function;
- it never reads a file, never asks the vault and never re-resolves a client. A
  second acquisition would mean a second prompt for a secret the caller is already
  holding;
- the environment is **required**: defaulting it would silently decide whether a
  run spends real quota or quietly goes to the test service.

Two signing representations are created from the same material on purpose — satcfdi
signs SOAP, while our opaque ``SigningIdentity`` is what the application sees.
Making one object satisfy both would push ``satcfdi`` inward.
"""

from __future__ import annotations

from dataclasses import dataclass

from satcfdi.models.signer import Signer  # type: ignore[import-untyped]
from satcfdi.pacs.sat import SAT, Environment  # type: ignore[import-untyped]

from sat_descarga_masiva.application.ports.gateways import SatGateway
from sat_descarga_masiva.application.ports.services import Clock
from sat_descarga_masiva.domain.model.credentials import SigningIdentity
from sat_descarga_masiva.infrastructure.credentials.client_fiel import ResolvedFiel
from sat_descarga_masiva.infrastructure.sat.gateways.satcfdi_gateway import SatcfdiGateway

__all__ = ["SatSession", "open_sat_session"]


@dataclass(frozen=True)
class SatSession:
    """One run's SAT access: the identity the application sees and the gateway it uses."""

    identity: SigningIdentity
    gateway: SatGateway


def open_sat_session(
    *,
    material: ResolvedFiel,
    environment: Environment,
    clock: Clock,
) -> SatSession:
    """Build the session, following the relationship the live acceptance test proved."""
    signer = Signer.load(material.certificate, material.private_key, material.password)
    sat = SAT(signer=signer, environment=environment)
    gateway: SatGateway = SatcfdiGateway(sat=sat, signer=material.identity, clock=clock)
    return SatSession(identity=material.identity, gateway=gateway)
