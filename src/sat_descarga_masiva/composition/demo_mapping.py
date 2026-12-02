"""The demo's chart of accounts: a real, versioned `AccountMapping` for the demo client.

§8a/mapping-config makes the chart a *human-owned, versioned* artifact, so the demo cannot
resolve a role with a dictionary buried in the accounting code — it has to hand the engine the
same value object a client's YAML file would. This module is that artifact, in Python, under
its own version:

- ``mapping_version`` is ``"demo-1"``: every posting the demo produces names the decision under
  which it was booked (§8/idempotency-fingerprint), and the version says plainly that a demo
  booked it;
- every ``AccountRole`` resolves, because a demo that left roles unmapped would report
  ``UNMAPPED_ACCOUNT`` on every line and prove nothing about the accounting stage;
- the demo concept's ``ClaveProdServ`` classifies as ``GASTO`` — a received purchase states no
  account role, so the chart supplies one (§8a/mapping-config's second edge).

Why ``composition``: choosing accounts is a configuration decision, and a demo chart compiled
into ``contabilidad`` or ``application`` would be a shipped accounting policy. The provider
below is the whole surface the engine sees, so nothing outside this module can tell the demo
chart from a client's YAML.

The account numbers are invented but internally consistent (assets ``1xx``, liabilities
``2xx``, revenue ``4xx``, cost/expense ``6xx``, other income ``7xx``) and never a real
client's chart.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from sat_descarga_masiva.application.ports.accounting import AccountMapping
from sat_descarga_masiva.composition.demo_assets import DEMO_CLAVE_PROD_SERV, DEMO_RFC
from sat_descarga_masiva.contabilidad.classification import AccountingCategory
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.errors import MappingNotConfigured
from sat_descarga_masiva.domain.model.value_objects import Rfc

__all__ = ["DEMO_MAPPING_VERSION", "DemoMappingProvider", "demo_mapping"]

#: The version every demo posting is keyed by (§8/idempotency-fingerprint). A real client's
#: chart would carry a date-based version; this one says "demo" and a run number.
DEMO_MAPPING_VERSION: Final[str] = "demo-1"

#: One account per role §8a's M3 set can name. A role absent here would be `UNMAPPED_ACCOUNT`,
#: which is the honest case for a real client and a broken demo for this one.
_DEMO_ACCOUNTS: Final[Mapping[AccountRole, str]] = {
    AccountRole.INGRESOS: "401-001",
    AccountRole.CLIENTES: "105-001",
    AccountRole.PROVEEDORES: "201-001",
    AccountRole.CLEARING: "102-099",
    AccountRole.IVA_TRASLADADO_COBRADO: "208-001",
    AccountRole.IVA_TRASLADADO_NO_COBRADO: "209-001",
    AccountRole.IVA_ACRED_PAGADO: "118-001",
    AccountRole.IVA_ACRED_PENDIENTE: "119-001",
    AccountRole.GASTO: "601-001",
    AccountRole.INVENTARIO: "115-001",
    AccountRole.ACTIVO_FIJO: "124-001",
    AccountRole.RETENCION_IVA_POR_COBRAR: "112-001",
    AccountRole.RETENCION_ISR_POR_COBRAR: "113-001",
    AccountRole.RETENCION_IVA_POR_PAGAR: "206-001",
    AccountRole.RETENCION_ISR_POR_PAGAR: "207-001",
    AccountRole.PAGOS_NO_APLICADOS: "101-099",
    AccountRole.IEPS_TRASLADADO: "208-002",
    AccountRole.IEPS_ACREDITABLE: "118-002",
    AccountRole.DIFERENCIA_CAMBIARIA_GANANCIA: "701-001",
    AccountRole.DIFERENCIA_CAMBIARIA_PERDIDA: "601-099",
}

#: §8a/mapping-config's ``ClaveProdServ → AccountingCategory`` table for the demo. One entry:
#: the concept the demo's committed CFDI carries. Everything else classifies to nothing, which
#: is the same answer a real chart gives for a product it never saw.
_DEMO_CLASSIFICATION: Final[Mapping[str, AccountingCategory]] = {
    DEMO_CLAVE_PROD_SERV: AccountingCategory.GASTO,
}


def demo_mapping() -> AccountMapping:
    """The demo client's chart, under its own version — a fresh value object each call.

    Built per call rather than cached: an `AccountMapping` is an immutable value, and a module
    level cache would be one more piece of state a provider could mutate by accident.
    """
    return AccountMapping(
        mapping_version=DEMO_MAPPING_VERSION,
        accounts=dict(_DEMO_ACCOUNTS),
        classification=dict(_DEMO_CLASSIFICATION),
    )


class DemoMappingProvider:
    """Implements `MappingProvider` for the demo client and refuses every other contributor.

    Refusing is not a limitation to work around: `MappingNotConfigured` is exactly what a real
    installation raises for a client whose chart nobody has written yet (§8a/mapping-config),
    and the demo must not be able to book a document into a client it was not configured for.
    """

    def __init__(self, client_rfc: Rfc | None = None) -> None:
        self._client_rfc = client_rfc if client_rfc is not None else Rfc(DEMO_RFC)

    def mapping_for(self, client_rfc: Rfc) -> AccountMapping:
        """The demo chart for the demo client; a configuration failure for anybody else."""
        if client_rfc != self._client_rfc:
            raise MappingNotConfigured(
                f"no account mapping for {client_rfc.value}: this installation is configured"
                f" for {self._client_rfc.value} only (§8a/mapping-config)"
            )
        return demo_mapping()
