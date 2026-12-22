"""Canonical engine vocabulary → es-MX display copy (§7b).

§7b: *"The CLI renders canonical engine results; it does not invent a parallel
domain vocabulary."* These tables are a translation and nothing more — every key
is an existing engine member, every value is copy, and no entry decides, orders or
classifies anything. A label is never a second state machine.

Three properties are deliberate:

- **Totality.** The maps are complete over their vocabularies and a lookup for an
  unlabelled member raises rather than rendering a shrug, so a canonical value
  added without copy fails the build instead of reaching a user as a blank line.
- **No invented timing.** A ``5011`` answer is ``descarga pendiente``: §7 forbids
  waiting in-process for a quota reset, so no label may imply a reset hour, an ETA
  or a countdown.
- **No fiscal or accounting wording.** ``NEEDS_REVIEW`` stays a posting state and
  the process flow's vocabulary is not translated here at all — those flows have no
  report consumer yet, and guessing their UX would be inventing one.

``error_label`` walks the exception hierarchy, so a new technical failure inherits
the nearest labelled ancestor (``SatClientError`` ⇒ ``error técnico``) and cannot
arrive unlabelled.
"""

from __future__ import annotations

from typing import cast

from sat_descarga_masiva.application.ports.progress import Activity
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.errors import (
    AuthenticationError,
    RequestValidationError,
    SatClientError,
    SatRequestFailedError,
    SatTimeoutError,
    SignatureError,
    SoapError,
    TransportError,
    UnexpectedSatResponseError,
    XmlParseError,
)

__all__ = [
    "ACTIVITY_LABELS",
    "ERROR_LABELS",
    "OUTCOME_LABELS",
    "REQUEST_STATE_LABELS",
    "activity_label",
    "error_label",
    "outcome_label",
    "request_state_label",
]

ACTIVITY_LABELS: dict[Activity, str] = {
    Activity.CHECKING_CREDENTIALS: "verificando credenciales",
    Activity.SUBMITTING_REQUEST: "enviando solicitud al SAT",
    Activity.POLLING: "consultando el estado de la solicitud",
    Activity.DOWNLOADING_PACKAGES: "descargando paquetes",
    Activity.INGESTING: "guardando la evidencia",
}
"""§7b's indeterminate waits: what the run is doing, never how long it will take."""

REQUEST_STATE_LABELS: dict[RequestState, str] = {
    RequestState.UNKNOWN: "sin estado",
    RequestState.ACCEPTED: "aceptada",
    RequestState.PROCESSING: "en proceso",
    RequestState.COMPLETED: "terminada",
    RequestState.ERROR: "con error",
    RequestState.REJECTED: "rechazada",
    RequestState.EXPIRED: "expirada",
}
"""EstadoSolicitud as a sentence, so the canonical state stays visible."""

OUTCOME_LABELS: dict[ErrorClassification, str] = {
    ErrorClassification.OK: "solicitud atendida",
    ErrorClassification.RETRY: "solicitud aún no resuelta",
    ErrorClassification.PARTITION: "rango no descargable: excede el tope del SAT",
    ErrorClassification.QUOTA_WAIT: "descarga pendiente",
    ErrorClassification.DUPLICATE: "solicitud duplicada",
    ErrorClassification.NOT_FOUND: "sin CFDI en el periodo",
    ErrorClassification.AUTHENTICATION: "credenciales rechazadas por el SAT",
    ErrorClassification.FATAL: "el SAT rechazó la solicitud",
    ErrorClassification.UNKNOWN: "respuesta del SAT no reconocida",
}
"""One phrase per classification, never per package count (§7/download-outcome).

``OK`` reads "solicitud atendida" rather than "descarga completada" because §7 lets
an ``OK`` answer carry zero packages; a completion-flavoured label would be false for
that legal case, and branching on the count to rescue it is exactly what
§7/download-outcome forbids.
"""

ERROR_LABELS: dict[type[SatClientError], str] = {
    AuthenticationError: "credenciales rechazadas por el SAT",
    RequestValidationError: "solicitud inválida",
    SoapError: "fallo en el servicio del SAT",
    XmlParseError: "respuesta XML no interpretable",
    SignatureError: "error de firma de la solicitud",
    TransportError: "fallo de comunicación con el SAT",
    SatTimeoutError: "el SAT no resolvió la solicitud a tiempo",
    UnexpectedSatResponseError: "respuesta inesperada del SAT",
    SatRequestFailedError: "el SAT rechazó la solicitud",
}
"""Technical-failure hierarchy → copy; every key is a ``SatClientError`` subclass."""

_UNLABELLED_FALLBACK = "error técnico"


def activity_label(activity: Activity) -> str:
    """What the run is doing, in es-MX (§7b's indeterminate display)."""
    return ACTIVITY_LABELS[activity]


def request_state_label(state: RequestState) -> str:
    """EstadoSolicitud in es-MX, without turning it into a new state."""
    return REQUEST_STATE_LABELS[state]


def outcome_label(classification: ErrorClassification) -> str:
    """The terminal result in es-MX — from the classification alone."""
    return OUTCOME_LABELS[classification]


def error_label(error: SatClientError) -> str:
    """The nearest labelled class in `error`'s hierarchy, or the base fallback."""
    for cls in type(error).__mro__:
        label = ERROR_LABELS.get(cast("type[SatClientError]", cls))
        if label is not None:
            return label
    return _UNLABELLED_FALLBACK
