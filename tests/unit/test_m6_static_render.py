"""M6-CLI-2: canonical values → stable, static es-MX lines (§7b).

§7b asks for output a person can "scroll back, copy, and correlate"; §12 keeps
animation timing out of the test contract. Both point the same way: the renderer
is a pure function of an engine value, so the tests assert exact text rather than
frames, and a redirected log reads exactly like a terminal.

Everything asserted here is a property of the text, not of a stream:

- one fact per line, ``clave: valor``, trimmed, no blank line;
- the result word depends on ``classification`` only — never on the package count,
  which §7/download-outcome forbids as a carrier of terminal meaning;
- SAT free text is flattened so it cannot break line discipline;
- the exception's own message/repr is never read, so neither English engine prose
  nor a secret can reach the terminal through it.
"""

from __future__ import annotations

import re

import pytest

from sat_descarga_masiva.application.ports.progress import Activity, UnitProgress
from sat_descarga_masiva.cli import render
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.errors import (
    SatClientError,
    SatRequestFailedError,
    SatTimeoutError,
)
from sat_descarga_masiva.domain.model.results import (
    DownloadOutcome,
    Package,
    RequestPackages,
)
from sat_descarga_masiva.domain.model.value_objects import PackageId, RequestId

RID = "4e80345d-917f-40bb-a98f-4a73939353c5"

_FACT = re.compile(r"^\S(?:.*\S)?$")
_TIMING = ("mañana", "reinicio", "reset", "esperando", "espera", "eta", "countdown", "hora")


def _outcome(
    classification: ErrorClassification,
    *batches: tuple[str, ...],
    state: RequestState = RequestState.COMPLETED,
) -> DownloadOutcome:
    packaged = tuple(
        RequestPackages(RequestId(RID), tuple(Package(PackageId(pid), b"PK") for pid in batch))
        for batch in batches
    )
    return DownloadOutcome(
        request_id=RequestId(RID), state=state, classification=classification, batches=packaged
    )


def _flat(lines: tuple[str, ...]) -> str:
    return "\n".join(lines)


# --- the summary: canonical facts, in a fixed order ------------------------


def test_a_clean_run_summarizes_the_canonical_facts() -> None:
    assert render.summary_lines(_outcome(ErrorClassification.OK, ("P1", "P2", "P3"))) == (
        f"solicitud: {RID}",
        "estado: terminada",
        "resultado: solicitud atendida",
        "paquetes: 3",
    )


def test_a_quota_wait_reads_as_pending_not_as_waiting() -> None:
    lines = render.summary_lines(
        _outcome(ErrorClassification.QUOTA_WAIT, state=RequestState.ACCEPTED)
    )

    assert "resultado: descarga pendiente" in lines
    assert [word for word in re.findall(r"\w+", _flat(lines)) if word in _TIMING] == []


def test_nothing_found_says_so_without_claiming_success() -> None:
    lines = render.summary_lines(_outcome(ErrorClassification.NOT_FOUND))

    assert "resultado: sin CFDI en el periodo" in lines
    assert "paquetes: 0" in lines


def test_a_partition_at_the_one_day_floor_is_not_a_silent_success() -> None:
    lines = render.summary_lines(
        _outcome(ErrorClassification.PARTITION, state=RequestState.ACCEPTED)
    )
    text = _flat(lines)

    assert "resultado: rango no descargable: excede el tope del SAT" in lines
    assert "atendida" not in text
    assert "paquetes: 0" in lines


def test_the_result_word_never_depends_on_the_package_count() -> None:
    """§7/download-outcome: classification carries the meaning, not ``len(packages)``."""

    def result_line(*batches: tuple[str, ...]) -> str:
        lines = render.summary_lines(_outcome(ErrorClassification.OK, *batches))
        return next(line for line in lines if line.startswith("resultado:"))

    assert result_line() == result_line(("P1", "P2", "P3"))


def test_packages_are_counted_across_partitioned_batches() -> None:
    lines = render.summary_lines(_outcome(ErrorClassification.OK, ("P1",), ("P2", "P3")))

    assert "paquetes: 3" in lines
    assert f"solicitud: {RID}" in lines


def test_rendering_is_a_pure_function_of_the_outcome() -> None:
    outcome = _outcome(ErrorClassification.OK, ("P1",))

    assert render.summary_lines(outcome) == render.summary_lines(outcome)


# --- activity and determinate progress ------------------------------------


def test_activity_and_progress_lines() -> None:
    assert render.activity_line(Activity.POLLING) == (
        "actividad: consultando el estado de la solicitud"
    )
    assert render.progress_line(UnitProgress(1, 3)) == "paquetes: 1/3"
    assert render.progress_line(UnitProgress(0, 2), unit_label="documentos") == "documentos: 0/2"


def test_progress_renders_no_percentage_and_no_locale_separator() -> None:
    line = render.progress_line(UnitProgress(1000, 2000))

    assert line == "paquetes: 1000/2000"
    assert "%" not in line
    assert "," not in line


# --- errors ---------------------------------------------------------------


def test_an_error_keeps_the_sat_context_and_drops_the_free_text_message() -> None:
    error = SatRequestFailedError(
        "SECRETO", estado_solicitud=5, cod_estatus="5002", mensaje="Solicitud rechazada"
    )

    lines = render.error_lines(error)

    assert lines[0] == "error: el SAT rechazó la solicitud"
    assert "código SAT: 5002" in lines
    assert "mensaje SAT: Solicitud rechazada" in lines
    assert "SECRETO" not in _flat(lines)


def test_an_error_without_sat_context_renders_only_its_label() -> None:
    assert render.error_lines(SatTimeoutError("boom")) == (
        "error: el SAT no resolvió la solicitud a tiempo",
    )


def test_rendering_never_reads_the_message_or_repr_of_the_exception() -> None:
    class _Explosive(SatClientError):
        def __str__(self) -> str:
            raise AssertionError("rendered the exception message")

        def __repr__(self) -> str:
            raise AssertionError("rendered the exception repr")

    assert render.error_lines(_Explosive("boom")) == ("error: error técnico",)


def test_sat_free_text_cannot_break_line_discipline() -> None:
    error = SatRequestFailedError(
        "boom", cod_estatus="5002", mensaje="primera\nsegunda\rtercera\x1b[0m"
    )

    lines = render.error_lines(error)

    assert len(lines) == 3
    assert "\x1b" not in _flat(lines)
    assert "mensaje SAT: primera segunda tercera [0m" in lines


def test_an_empty_sat_mensaje_adds_no_empty_line() -> None:
    error = SatRequestFailedError("boom", cod_estatus="5002", mensaje="   \n ")

    assert render.error_lines(error) == (
        "error: el SAT rechazó la solicitud",
        "código SAT: 5002",
    )


# --- shape, in one place ---------------------------------------------------


@pytest.mark.parametrize(
    "lines",
    [
        render.summary_lines(_outcome(ErrorClassification.OK, ("P1",))),
        render.summary_lines(_outcome(ErrorClassification.QUOTA_WAIT, state=RequestState.ACCEPTED)),
        render.error_lines(SatTimeoutError("boom")),
        (render.activity_line(Activity.CHECKING_CREDENTIALS),),
        (render.progress_line(UnitProgress(2, 2)),),
    ],
)
def test_every_line_is_one_trimmed_fact(lines: tuple[str, ...]) -> None:
    for line in lines:
        assert _FACT.match(line), line
        assert ": " in line, line
        assert "\t" not in line
        assert "\r" not in line
        assert "\x1b" not in line
