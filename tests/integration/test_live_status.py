"""§6a live status acceptance test (opt-in, never CI).

Asks the SAT's REAL public consulta (the service behind the QR code of a CFDI) about ONE real
document and checks what the adapter makes of the answer. It needs **no FIEL**.

    SAT_STATUS_CFDI_XML   path to one real CFDI XML (kept outside the repository; never committed)

Usage::

    SAT_STATUS_CFDI_XML=/path/to/cfdi.xml
    pytest -m integration -s tests/integration/test_live_status.py

- Variable missing -> SKIPPED.
- Present -> the test really talks to the SAT, and FAILS if the answer cannot be read.
- ``-s`` prints the raw answer's keys and status words (no RFCs, no amounts) so the exact key names
  the service sends (``Estado`` vs ``EstadoCFDI``) are confirmed by the server, not assumed.
- Never run by CI / ``make check`` (they invoke ``pytest -m "not integration"``).
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import pytest
from lxml import etree

from sat_descarga_masiva.application.ports.status import StatusQuery
from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocumentStatus
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.infrastructure.sat.status_consulta import (
    ConsultaStatusPolicy,
    live_status_policy,
    map_consulta_answer,
)

pytestmark = pytest.mark.integration

_ENV = "SAT_STATUS_CFDI_XML"


def _query_from(path: Path) -> StatusQuery:
    root = etree.parse(str(path)).getroot()
    emisor = root.find("{*}Emisor")
    receptor = root.find("{*}Receptor")
    timbre = root.find("{*}Complemento/{*}TimbreFiscalDigital")
    assert emisor is not None
    assert receptor is not None
    assert timbre is not None
    return StatusQuery(
        uuid=Uuid(timbre.get("UUID", "")),
        emisor_rfc=Rfc(emisor.get("Rfc", "")),
        receptor_rfc=Rfc(receptor.get("Rfc", "")),
        total=Decimal(root.get("Total", "")),
    )


@pytest.fixture
def query() -> StatusQuery:
    value = os.environ.get(_ENV)
    if not value:
        pytest.skip(f"{_ENV} is not set")
    return _query_from(Path(value))


def test_the_real_consulta_answers_and_the_adapter_reads_it(
    query: StatusQuery, capsys: pytest.CaptureFixture[str]
) -> None:
    """The server is authoritative: upper-case UUID, 17-char total, and the real key names."""
    policy = live_status_policy("produccion")
    assert isinstance(policy, ConsultaStatusPolicy)

    raw = policy._factory().status(  # noqa: SLF001 - the raw answer is what this test confirms
        {
            "Emisor": {"Rfc": query.emisor_rfc.value},
            "Receptor": {"Rfc": query.receptor_rfc.value},
            "Total": format(query.total, "017.6f"),
            "Complemento": {"TimbreFiscalDigital": {"UUID": query.uuid.value}},
        }
    )
    with capsys.disabled():
        print("\nconsulta keys:", sorted(raw))  # noqa: T201
        print(  # noqa: T201
            "consulta words:",
            {
                key: raw.get(key)
                for key in (
                    "CodigoEstatus",
                    "Estado",
                    "EstadoCFDI",
                    "EsCancelable",
                    "EstatusCancelacion",
                )
            },
        )

    assert raw.get("CodigoEstatus"), "the service sent no CodigoEstatus"
    assert raw.get("Estado") or raw.get("EstadoCFDI"), "no state key under either name"

    observation = policy.verify(query)

    assert observation is not None, "a live answer must never read as 'no observation'"
    assert observation.status is map_consulta_answer(raw)
    # A real, stamped document is found: UNKNOWN here would mean the query shape is rejected.
    assert observation.status in {FiscalDocumentStatus.VIGENTE, FiscalDocumentStatus.CANCELLED}
