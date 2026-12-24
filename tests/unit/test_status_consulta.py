"""PR 0 — the SAT per-UUID consulta adapter and its composite → enum table (§6a).

The expected values are **not** read from the code under test. They come from the SAT's
published ConsultaCFDIService vocabulary, which is what the adapter must translate:

- ``Estado``: ``Vigente`` | ``Cancelado`` | ``No Encontrado``;
- ``CodigoEstatus``: ``S - Comprobante obtenido satisfactoriamente.`` (found) or
  ``N - 601 La expresión impresa proporcionada no es válida.`` /
  ``N - 602 Comprobante no encontrado.`` (not found);
- ``EstatusCancelacion`` (only when a cancellation was requested): ``En proceso`` |
  ``Solicitud rechazada`` | ``Plazo vencido`` | ``Cancelado sin aceptación`` |
  ``Cancelado con aceptación``.

The sign-off decision (D3): a *Vigente* CFDI whose cancellation is **in process** is uncertain,
so it maps to ``UNKNOWN`` — neither ``VIGENTE`` nor ``CANCELLED``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from sat_descarga_masiva.application.ports.status import StatusQuery
from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocumentStatus as Status
from sat_descarga_masiva.domain.model.value_objects import Rfc, Uuid
from sat_descarga_masiva.infrastructure.sat.status_consulta import (
    ConsultaStatusPolicy,
    map_consulta_answer,
)

FOUND = "S - Comprobante obtenido satisfactoriamente."
NOT_FOUND = "N - 602: Comprobante no encontrado."

QUERY = StatusQuery(
    uuid=Uuid("4e80345d-917f-40bb-a98f-4a73939353c5"),
    emisor_rfc=Rfc("AAA010101AAA"),
    receptor_rfc=Rfc("LALL850711DU2"),
    total=Decimal("1160.00"),
)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"CodigoEstatus": FOUND, "Estado": "Vigente", "EstatusCancelacion": None}, Status.VIGENTE),
        ({"CodigoEstatus": FOUND, "Estado": "Vigente", "EstatusCancelacion": ""}, Status.VIGENTE),
        (
            {
                "CodigoEstatus": FOUND,
                "Estado": "Vigente",
                "EstatusCancelacion": "Solicitud rechazada",
            },
            Status.VIGENTE,
        ),
        (
            {"CodigoEstatus": FOUND, "Estado": "Vigente", "EstatusCancelacion": "Plazo vencido"},
            Status.VIGENTE,
        ),
        (
            {"CodigoEstatus": FOUND, "Estado": "Vigente", "EstatusCancelacion": "En proceso"},
            Status.UNKNOWN,
        ),
        (
            {"CodigoEstatus": FOUND, "Estado": "Vigente", "EstatusCancelacion": "algo nuevo"},
            Status.UNKNOWN,
        ),
        (
            {
                "CodigoEstatus": FOUND,
                "Estado": "Cancelado",
                "EstatusCancelacion": "Cancelado sin aceptación",
            },
            Status.CANCELLED,
        ),
        (
            {
                "CodigoEstatus": FOUND,
                "Estado": "Cancelado",
                "EstatusCancelacion": "Cancelado con aceptación",
            },
            Status.CANCELLED,
        ),
        ({"CodigoEstatus": NOT_FOUND, "Estado": "No Encontrado"}, Status.UNKNOWN),
        # A vigente word under a "not found" code is never trusted.
        ({"CodigoEstatus": NOT_FOUND, "Estado": "Vigente"}, Status.UNKNOWN),
        ({"CodigoEstatus": FOUND}, Status.UNKNOWN),
        ({"Estado": "Vigente"}, Status.UNKNOWN),
        ({}, Status.UNKNOWN),
        (
            {"CodigoEstatus": FOUND, "Estado": "VIGENTE ", "EstatusCancelacion": None},
            Status.VIGENTE,
        ),
        ({"CodigoEstatus": FOUND, "Estado": "Quién sabe"}, Status.UNKNOWN),
    ],
)
def test_the_composite_table_maps_the_published_vocabulary(
    answer: dict[str, str | None], expected: Status
) -> None:
    assert map_consulta_answer(answer) is expected


def test_the_state_is_read_from_estadocfdi_when_estado_is_absent() -> None:
    """The live test confirms which key SAT sends; either one must give the same table result."""
    assert map_consulta_answer({"CodigoEstatus": FOUND, "EstadoCFDI": "Vigente"}) is Status.VIGENTE
    assert (
        map_consulta_answer(
            {"CodigoEstatus": FOUND, "EstadoCFDI": "Vigente", "EstatusCancelacion": "En proceso"}
        )
        is Status.UNKNOWN
    )
    assert (
        map_consulta_answer({"CodigoEstatus": FOUND, "EstadoCFDI": "Cancelado"}) is Status.CANCELLED
    )


class _Client:
    def __init__(self, answer: Any = None, error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.seen: dict[str, Any] | None = None

    def status(self, cfdi: dict[str, Any]) -> Any:
        self.seen = cfdi
        if self.error is not None:
            raise self.error
        return self.answer


def test_the_query_is_shaped_the_way_satcfdi_reads_it() -> None:
    """``SAT.status`` indexes Emisor/Receptor/Total/TFD; the total is the printed 17-char form."""
    client = _Client({"CodigoEstatus": FOUND, "Estado": "Vigente", "EstatusCancelacion": None})
    observation = ConsultaStatusPolicy(lambda: client).verify(QUERY)

    assert observation is not None
    assert observation.status is Status.VIGENTE
    assert client.seen == {
        "Emisor": {"Rfc": "AAA010101AAA"},
        "Receptor": {"Rfc": "LALL850711DU2"},
        "Total": "0000001160.000000",  # 10 integer digits, 6 decimals — by the SAT's layout
        # The UUID goes out exactly as the domain holds it: upper-case, as the SAT prints the TFD.
        "Complemento": {"TimbreFiscalDigital": {"UUID": "4E80345D-917F-40BB-A98F-4A73939353C5"}},
    }


@pytest.mark.parametrize(
    "client",
    [
        _Client(error=TimeoutError("slow")),
        _Client(error=ConnectionError("down")),
        _Client(error=ValueError("garbled")),
        _Client(answer=None),
        _Client(answer={}),
        _Client(answer="not a mapping"),
    ],
)
def test_no_answer_is_no_observation_never_vigente_and_never_a_crash(client: _Client) -> None:
    assert ConsultaStatusPolicy(lambda: client).verify(QUERY) is None


def test_a_factory_that_cannot_build_a_client_is_no_observation() -> None:
    def broken() -> _Client:
        raise RuntimeError("no network stack")

    assert ConsultaStatusPolicy(broken).verify(QUERY) is None


def test_the_evidence_hash_is_stable_and_changes_with_the_answer() -> None:
    first = {"CodigoEstatus": FOUND, "Estado": "Vigente", "EstatusCancelacion": None}
    reordered = {"EstatusCancelacion": None, "Estado": "Vigente", "CodigoEstatus": FOUND}
    changed = {**first, "EstatusCancelacion": "En proceso"}

    def hash_of(answer: dict[str, str | None]) -> str:
        observation = ConsultaStatusPolicy(lambda: _Client(answer)).verify(QUERY)
        assert observation is not None
        return observation.source_hash

    assert hash_of(first) == hash_of(reordered)
    assert hash_of(first) != hash_of(changed)
    assert len(hash_of(first)) == 64
