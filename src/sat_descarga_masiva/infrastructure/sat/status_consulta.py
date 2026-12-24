"""Adapter over the SAT's public per-UUID consulta (``ConsultaCFDIService``), §6a.

The service is the one behind the QR code printed on a CFDI: it takes the emisor RFC, the
receptor RFC, the total and the UUID, and needs **no FIEL and no token**. ``satcfdi`` exposes it
as ``SAT.status``; this module is the only place that knows the SAT's words, and it maps them to
``FiscalDocumentStatus`` at this boundary (never a raw token into the domain).

The composite → enum table (the one that needs human sign-off, pinned in AGENT.md §6a):

=================  ==========  ===========================================  ==============
``CodigoEstatus``  ``Estado``  ``EstatusCancelacion``                       Result
=================  ==========  ===========================================  ==============
``S - ...``        Vigente     empty / ``Solicitud rechazada`` /             ``VIGENTE``
                               ``Plazo vencido``
``S - ...``        Vigente     ``En proceso`` (a cancellation is pending)    ``UNKNOWN``
``S - ...``        Vigente     any other word                                ``UNKNOWN``
``S - ...``        Cancelado   any                                           ``CANCELLED``
anything else      any         any (``N - 601``, ``No Encontrado``, empty)   ``UNKNOWN``
=================  ==========  ===========================================  ==============

Only an explicit, recognised "vigente with no cancellation pending" yields ``VIGENTE``; every
unrecognised combination is ``UNKNOWN`` — never a presumption that an unread status is vigente.
A transport error, timeout or malformed reply yields no observation at all (``None``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any, Final, Protocol

from sat_descarga_masiva.application.ports.status import StatusObservation, StatusQuery
from sat_descarga_masiva.domain.model.fiscal_document import FiscalDocumentStatus

__all__ = ["ConsultaStatusPolicy", "map_consulta_answer"]

_VIGENTE_WORD: Final[str] = "vigente"
_CANCELADO_WORD: Final[str] = "cancelado"
_FOUND_PREFIX: Final[str] = "s"

#: ``EstatusCancelacion`` values that leave a vigente CFDI vigente: no request, or one that
#: ended without cancelling it. ``En proceso`` is deliberately absent.
_NO_PENDING_CANCELLATION: Final[frozenset[str]] = frozenset(
    {"", "solicitud rechazada", "plazo vencido"}
)


class _StatusClient(Protocol):
    def status(self, cfdi: dict[str, Any]) -> dict[str, str | None]: ...


def map_consulta_answer(answer: Mapping[str, str | None]) -> FiscalDocumentStatus:
    """Apply the signed-off composite table to one SAT answer (see the module docstring)."""
    code = _word(answer.get("CodigoEstatus"))
    # The service names the state ``Estado``; ``EstadoCFDI`` is read as a fallback because the
    # exact key is confirmed only by the opt-in live test. Neither present => UNKNOWN below.
    estado = _word(answer.get("Estado") or answer.get("EstadoCFDI"))
    cancellation = _word(answer.get("EstatusCancelacion"))
    if not code.startswith(_FOUND_PREFIX):
        return FiscalDocumentStatus.UNKNOWN
    if estado == _CANCELADO_WORD:
        return FiscalDocumentStatus.CANCELLED
    if estado == _VIGENTE_WORD and cancellation in _NO_PENDING_CANCELLATION:
        return FiscalDocumentStatus.VIGENTE
    return FiscalDocumentStatus.UNKNOWN


def _word(value: str | None) -> str:
    return (value or "").strip().lower()


def _evidence_hash(answer: Mapping[str, str | None]) -> str:
    canonical = json.dumps(dict(answer), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _total_text(query: StatusQuery) -> str:
    """The SAT's printed-expression total: 10 integer digits and 6 decimals."""
    return format(query.total, "017.6f")


class ConsultaStatusPolicy:
    """``StatusVerificationPolicy`` over ``satcfdi``'s ``SAT.status`` (public service)."""

    def __init__(self, client_factory: Callable[[], _StatusClient]) -> None:
        self._factory = client_factory
        self._client: _StatusClient | None = None

    def verify(self, query: StatusQuery) -> StatusObservation | None:
        try:
            if self._client is None:
                self._client = self._factory()
            answer = self._client.status(_cfdi_stub(query))
        except Exception:  # noqa: BLE001 - any transport/parse failure is "no observation"
            return None
        if not isinstance(answer, Mapping) or not answer:
            return None
        return StatusObservation(
            status=map_consulta_answer(answer), source_hash=_evidence_hash(answer)
        )


def _cfdi_stub(query: StatusQuery) -> dict[str, Any]:
    """The only fields ``SAT.status`` reads, shaped the way it indexes them."""
    return {
        "Emisor": {"Rfc": query.emisor_rfc.value},
        "Receptor": {"Rfc": query.receptor_rfc.value},
        "Total": _total_text(query),
        "Complemento": {"TimbreFiscalDigital": {"UUID": query.uuid.value}},
    }


def live_status_policy(ambiente: str) -> ConsultaStatusPolicy:
    """The production policy for ``ambiente`` (``produccion`` or ``pruebas``); no FIEL needed."""

    def build() -> _StatusClient:
        from satcfdi.pacs.sat import (  # type: ignore[import-untyped]  # noqa: PLC0415
            SAT,
            Environment,
        )

        environment = Environment.TEST if ambiente == "pruebas" else Environment.PRODUCTION
        client: _StatusClient = SAT(signer=None, environment=environment)
        return client

    return ConsultaStatusPolicy(build)
