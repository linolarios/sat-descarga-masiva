"""The screen payloads as the page reads them: one projection, one place.

``contract.py`` is the app-state wire and is frozen (B4): the four error codes and
``state_to_wire`` are unchanged by this milestone, so the menu's payloads get their own
module. Two functions and nothing else — the bridge calls them, the page parses what
they return, and neither the port nor the transport learns a JSON shape.

Rules, the same ones ``contract.py`` keeps:

- **Bytes, never types.** Enums are written as their string values; ``None`` is written
  as ``null`` rather than omitted, so the page never has to tell "absent" from "empty".
- **No policy.** A view is projected as it is. Whether a screen may run, whether a
  result is a simulation, whether a level is ready: those are answers the provider
  already gave, and re-deciding them here would be a second opinion.
- **Snake case.** The wire is the port's vocabulary with ``snake_case`` keys, exactly
  as ``state_to_wire`` writes ``available_commands``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from sat_descarga_masiva.application.ports.desktop_progress import (
    OperationReport,
    ProgressSnapshot,
)
from sat_descarga_masiva.application.ports.desktop_screens import (
    AccountsView,
    ConfigurationField,
    ConfigurationView,
    DownloadView,
    ExportRecord,
    FieldError,
    HistoryRecord,
    HistoryView,
    OperationProgress,
    OperationResult,
    Period,
    ProcessView,
    ScreenOutcome,
    ScreenView,
    VerificationCheck,
    VerificationView,
)

__all__ = ["progress_to_wire", "screen_outcome_to_wire", "screen_view_to_wire"]


def _period_to_wire(period: Period) -> dict[str, Any]:
    return {"year": period.year, "month": period.month}


def _record_to_wire(record: HistoryRecord) -> dict[str, Any]:
    return {
        "run_id": record.run_id,
        "period": _period_to_wire(record.period),
        "outcome": record.outcome.value,
        "documents": record.documents,
        "packages": record.packages,
        "detail": record.detail,
        "client_rfc": record.client_rfc,
        "started_at": None if record.started_at is None else record.started_at.isoformat(),
        "finished_at": None if record.finished_at is None else record.finished_at.isoformat(),
        "exports": [_export_to_wire(export) for export in record.exports],
    }


def _export_to_wire(export: ExportRecord) -> dict[str, Any]:
    """One report: its kind, its name, whether the file is there — never a directory."""
    return {
        "kind": export.kind,
        "file_name": export.file_name,
        "present": export.present,
        "generated_by_this_run": export.generated_by_this_run,
    }


def _check_to_wire(check: VerificationCheck) -> dict[str, Any]:
    return {"check": check.check, "ok": check.ok, "detail": check.detail}


def _progress_to_wire(progress: OperationProgress) -> dict[str, Any]:
    return {
        "status": progress.status.value,
        "stage": progress.stage,
        "completed": progress.completed,
        "total": progress.total,
    }


def _result_to_wire(result: OperationResult) -> dict[str, Any]:
    return {
        "kind": result.kind,
        "simulated": result.simulated,
        "documents": result.documents,
        "packages": result.packages,
        "detail": result.detail,
    }


def _error_to_wire(error: FieldError) -> dict[str, Any]:
    return {"field": error.field, "reason": error.reason}


def screen_view_to_wire(view: ScreenView) -> dict[str, Any]:
    """One screen's data, as the page reads it."""
    if isinstance(view, DownloadView):
        return {
            "screen": "download",
            "periods": [_period_to_wire(period) for period in view.periods],
            "available": view.available,
            "detail": view.detail,
        }
    if isinstance(view, ProcessView):
        return {
            "screen": "process",
            "periods": [_period_to_wire(period) for period in view.periods],
            "available": view.available,
            "detail": view.detail,
            "blockers": list(view.blockers),
            "unassigned_count": len(view.unassigned_roles),
            "unassigned_roles": list(view.unassigned_roles),
        }
    if isinstance(view, AccountsView):
        return {
            "screen": "accounts",
            "status": view.status,
            "mapping_version": view.mapping_version,
            "detail": view.detail,
            "rows": [
                {"role": row.role, "account": row.account, "assigned": row.assigned}
                for row in view.rows
            ],
            "unassigned_count": view.unassigned_count,
            "unassigned_roles": list(view.unassigned_roles),
        }
    if isinstance(view, HistoryView):
        return {
            "screen": "history",
            "records": [_record_to_wire(record) for record in view.records],
            "record": None if view.record is None else _record_to_wire(view.record),
            "detail": view.detail,
        }
    if isinstance(view, VerificationView):
        return {
            "screen": "verify",
            "level": view.level.value,
            "checks": [_check_to_wire(check) for check in view.checks],
            "detail": view.detail,
        }
    if isinstance(view, ConfigurationView):
        return {
            "screen": "configure",
            # ``readiness`` is `[C]`'s whole point: five prerequisites, each with a code so
            # the page can say what is done and what the next step is (§4).
            "readiness": [
                {"item": item.item, "ready": item.ready, "detail": item.detail}
                for item in view.readiness
            ],
            "hints": list(view.hints),
            # CSF-derived facts travel as **information**, never as form fields: a field is
            # something the page draws an input for, and these are values the application
            # reports. Keeping them out of ``fields`` is what stops a generic renderer from
            # printing their internal names (P0: CONTRIBUYENTE_RAZON_SOCIAL, REGIMEN, …).
            "csf": _csf_facts_to_wire(view.fields),
            # ``options`` travels with the field: a value that must be one of a closed
            # set is a choice the page draws as a dropdown, and dropping the set here
            # would leave it drawing a text box for a value only the folder can name.
            # ``read_only`` travels for the same reason: a value the application reports
            # rather than accepts (the chosen folder) must not be drawn as something a
            # person can type into.
            # ``secret``, ``action`` and ``group`` travel because they are *what to draw* and
            # *which form to submit*: without them the page would have to recognise field names
            # to know a password is masked, a value is picked with a dialog, or a field belongs
            # to the credentials form rather than the settings one. None of the three carries a
            # value: a secret field's ``value`` is always empty.
            "fields": [
                {
                    "field": field.field,
                    "value": field.value,
                    "options": list(field.options),
                    "read_only": field.read_only,
                    "secret": field.secret,
                    "action": field.action,
                    "group": field.group,
                }
                for field in view.fields
                if field.field not in _CSF_FACT_FIELDS
            ],
        }
    raise TypeError(f"no wire shape for {type(view).__name__}")


#: The `ConfigurationField` names that carry constancia-derived information. They are
#: projected as :func:`_csf_facts_to_wire` instead of as fields, so the presentation layer
#: cannot draw them as inputs and cannot print an internal identifier for them. The
#: provider keeps producing them unchanged — this list is a *projection* concern only.
_CSF_FACT_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "contribuyente_razon_social",
        "contribuyente_persona_tipo",
        "contribuyente_obligaciones",
        "regimen",
        "csf_archivo",
        "csf_estado",
    }
)


def _csf_facts_to_wire(fields: Sequence[ConfigurationField]) -> dict[str, str | None]:
    """The constancia's own facts, by presentation-safe key — the single place they travel."""
    facts: dict[str, str | None] = dict.fromkeys(
        ("documento", "estado", "razon_social", "persona", "regimen", "obligaciones")
    )
    by_name = {field.field: field.value for field in fields if field.field in _CSF_FACT_FIELDS}
    facts["documento"] = by_name.get("csf_archivo") or None
    facts["estado"] = by_name.get("csf_estado") or None
    facts["razon_social"] = by_name.get("contribuyente_razon_social") or None
    facts["persona"] = by_name.get("contribuyente_persona_tipo") or None
    facts["regimen"] = by_name.get("regimen") or None
    facts["obligaciones"] = by_name.get("contribuyente_obligaciones") or None
    return facts


def screen_outcome_to_wire(outcome: ScreenOutcome) -> dict[str, Any]:
    """One action's answer: the request's fate, the simulation, and the new view."""
    return {
        "accepted": outcome.accepted,
        "detail": outcome.detail,
        "stages": [_progress_to_wire(stage) for stage in outcome.stages],
        "result": None if outcome.result is None else _result_to_wire(outcome.result),
        "errors": [_error_to_wire(error) for error in outcome.errors],
        "view": None if outcome.view is None else screen_view_to_wire(outcome.view),
    }


def progress_to_wire(snapshot: ProgressSnapshot, report: OperationReport | None) -> dict[str, Any]:
    """The operation channel as the page polls it: the instant, plus its terminal report."""
    return {
        "operation": snapshot.operation,
        "running": snapshot.running,
        "activity": snapshot.activity,
        "completed": snapshot.completed,
        "total": snapshot.total,
        "sequence": snapshot.sequence,
        "period": snapshot.period,
        "direction": snapshot.direction,
        "phase": snapshot.phase,
        "waited_seconds": snapshot.waited_seconds,
        "report": None
        if report is None
        else {
            "operation": report.operation,
            "accepted": report.accepted,
            "finished": report.finished,
            "packages": report.packages,
            "documents": report.documents,
            "xmls": report.xmls,
            "detail": report.detail,
            "status": report.status,
            "failed_stage": report.failed_stage,
            "stages": [
                {"stage": stage.stage, "counts": dict(stage.counts), "message": stage.message}
                for stage in report.stages
            ],
            "units": [
                {
                    "period": unit.period,
                    "direction": unit.direction,
                    "status": unit.status,
                    "request_id": unit.request_id,
                    "request_state": unit.request_state,
                    "code": unit.code,
                    "message": unit.message,
                    "packages": unit.packages,
                    "xmls": unit.xmls,
                    "error": unit.error,
                    "detail": unit.detail,
                }
                for unit in report.units
            ],
            "outputs": list(report.outputs),
        },
    }
