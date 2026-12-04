"""PipelineRun — one flow execution for one client (§7). Domain-only.

§7: "Both flows log to `/logs/<run-timestamp>.log` and persist
`PipelineRun{run_id, flow, client_rfc, period, status, failed_stage,
per_stage{counts,message}}`".

Representation choices, each traced to §7:
- ``flow`` names exactly the two flows §7 specifies ("**Download flow:**",
  "**Process flow …:**"); no extra flows are invented.
- ``status`` reuses the existing M1 processing-state vocabulary
  (:class:`JobStatus` — RUNNING/COMPLETED/FAILED) instead of minting a second
  one for the same lifecycle.
- ``period`` is the ``YYYY-MM`` period §7/§9 use ("don't let the agent invent
  period semantics"); it stays a plain string, absent for a Download flow.
- ``started_at``/``finished_at`` are the timestamps the run log is named after
  (§7: ``/logs/<run-timestamp>.log``) and the operational fields §7's
  "status/failed_stage/per_stage" update during a run.

Unlike the ledger's append-only facts, a `PipelineRun` is a *processing-state*
record: its own run row legitimately moves (RUNNING -> COMPLETED/FAILED).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.value_objects import Period, Rfc

#: The identity a Process run had before it named its taxpayer: the period alone, so two
#: clients processing one month shared a ``run_id`` and the repository's upsert let the
#: second overwrite the first. Recognized — never minted — so a stored id can be led back
#: to the row that owns it.
_LEGACY_PROCESS_RUN_ID = re.compile(r"^process-(\d{4}-(?:0[1-9]|1[0-2]))$")


def process_run_id(client_rfc: Rfc, period: str) -> str:
    """The stable identity of one Process run: one row per taxpayer *and* period.

    §7's run is "one flow execution for one client", and the two things a Process run is
    about are the client and the month. So both are in the id, and the same client
    re-running the same month answers to the same row (the repository's upsert updates it,
    which is what keeps History at one entry per taxpayer-month and keeps a re-run from
    booking anything twice), while two clients share nothing but the month.

    Built from the same ``Rfc`` and the same period the run row itself records, so the id
    and the row's ``client_rfc``/``period`` columns cannot disagree.
    """
    return f"process-{client_rfc.value}-{Period(period).value}"


def legacy_process_run_period(run_id: str) -> str | None:
    """The month a pre-taxpayer ``process-YYYY-MM`` id encodes, or ``None`` for any other id.

    The only reader of the old shape: a stored id states a month and nothing about who
    owns it, which is exactly why the owner has to come from the row's own ``client_rfc``.
    """
    match = _LEGACY_PROCESS_RUN_ID.match(run_id)
    return None if match is None else match.group(1)


class PipelineFlow(StrEnum):
    """The two flows of §7 — Download (SAT acquisition) and Process (period)."""

    DOWNLOAD = "download"
    PROCESS = "process"


@dataclass(frozen=True)
class StageReport:
    """Per-stage outcome for one run: §7's ``per_stage{counts,message}``.

    ``counts`` is an ordered ``(key, count)`` tuple so a stage can report its own
    counters without this module enumerating stage-specific counter *names*
    (which AGENT.md does not specify).
    """

    stage: str
    message: str | None = None
    counts: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class PipelineRun:
    """One Download or Process run for one client.

    ``run_id`` is the run's stable identity, and for a Process run it is
    :func:`process_run_id`'s ``process-{RFC}-{YYYY-MM}``: the row a taxpayer re-processes
    a month into is the row it already has. ``client_rfc``/``period`` carry the same two
    facts as columns, so a stored id can be checked against its own row.
    """

    run_id: str
    flow: PipelineFlow
    client_rfc: Rfc
    status: JobStatus
    started_at: datetime
    period: str | None = None
    failed_stage: str | None = None
    per_stage: tuple[StageReport, ...] = ()
    finished_at: datetime | None = None
