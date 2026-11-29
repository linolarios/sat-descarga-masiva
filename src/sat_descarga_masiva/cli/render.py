"""Canonical value → static es-MX line, as a pure function (§7b).

Every function here takes an engine value and returns text. No stream, no clock, no
environment, no widget — which is what makes the static path deterministic and lets
the tests assert exact output instead of frame timing (§12 keeps animation out of
the test contract).

The shape is fixed on purpose: **one fact per line, ``clave: valor``, trimmed, no
blank separator, no tab, no carriage return, no escape sequence**. A redirected log
and a terminal therefore read identically, which is what §7b asks of errors — *"a
person must be able to scroll back, copy them, and correlate them"*.

Two refusals are structural rather than stylistic:

- the result line depends on ``classification`` alone, never on the package count,
  because §7/download-outcome forbids the count from carrying terminal meaning;
- the error renderer reads the exception's *typed* attributes only. Its message and
  repr are never touched, so English engine prose stays out of Spanish output and a
  secret cannot reach a terminal through an exception string (AGENT.md §2 #6).
"""

from __future__ import annotations

from sat_descarga_masiva.application.ports.progress import Activity, UnitProgress
from sat_descarga_masiva.cli.labels import (
    activity_label,
    error_label,
    outcome_label,
    request_state_label,
)
from sat_descarga_masiva.domain.errors import (
    SatClientError,
    SatRequestFailedError,
    UnexpectedSatResponseError,
)
from sat_descarga_masiva.domain.model.results import DownloadOutcome

__all__ = ["activity_line", "error_lines", "progress_line", "summary_lines"]


def activity_line(activity: Activity) -> str:
    """One in-flight fact: what the run is doing right now."""
    return f"actividad: {activity_label(activity)}"


def progress_line(progress: UnitProgress, *, unit_label: str = "paquetes") -> str:
    """One determinate fact: real completed units of a real total.

    Formatted without thousands separators and without a percentage — the ratio is
    already honest, and a locale-dependent digit string would not be stable across
    machines.
    """
    return f"{unit_label}: {progress.completed}/{progress.total}"


def summary_lines(outcome: DownloadOutcome) -> tuple[str, ...]:
    """The stable execution summary §7b asks for: canonical facts, fixed order.

    ``request_id``/``state`` describe the last executed request (§7/download-outcome),
    so this summary makes no claim about a partitioned run's provenance; the package
    count is the honest total across batches.
    """
    return (
        f"solicitud: {outcome.request_id.value}",
        f"estado: {request_state_label(outcome.state)}",
        f"resultado: {outcome_label(outcome.classification)}",
        f"paquetes: {len(outcome.packages)}",
    )


def error_lines(error: SatClientError) -> tuple[str, ...]:
    """A technical failure as static copy: the label, plus SAT context when carried.

    The SAT ``mensaje`` is the protocol's own Spanish text, so it is shown — flattened
    to a single line, because free text must not be able to forge output structure.
    """
    lines = [f"error: {error_label(error)}"]
    if isinstance(error, SatRequestFailedError | UnexpectedSatResponseError):
        cod_estatus = _flatten(error.cod_estatus)
        mensaje = _flatten(error.mensaje)
        if cod_estatus:
            lines.append(f"código SAT: {cod_estatus}")
        if mensaje:
            lines.append(f"mensaje SAT: {mensaje}")
    return tuple(lines)


def _flatten(text: str) -> str:
    """One printable line: control characters become spaces, runs collapse."""
    printable = "".join(character if character.isprintable() else " " for character in text)
    return " ".join(printable.split())
