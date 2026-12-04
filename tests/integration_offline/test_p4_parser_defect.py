"""Acceptance: our own bug is a failed *run*, a bad CFDI is one counted document (§7).

The parser now translates only what `satcfdi` raises while it reads the bytes. Everything above
that call is this repository's mapping, so a fault there is a defect, and §7 is explicit about
what a defect gets: the orchestrator persists the run as failed at that stage **and re-raises**,
which is the opposite of what a malformed document gets (a count and the batch continues).

This module pins the difference end to end, on the real provider, the real fiscal stage and the
real database — because "the exception propagates" is a claim about the *run row*, not about a
unit test's frame:

- a deliberate `ValueError` in our own `_text` helper → run FAILED at `fiscal`, the defect's text
  in the persisted stage report, nothing counted as a quarantined or failed *document*, and no
  projection row written;
- whereas a genuinely undatable CFDI is counted ``failed=1`` and the month still completes
  (`tests/integration_offline/test_p4_undated_document.py`), which is the behaviour this must
  not be confused with.

No network, no credentials: the gateway is scripted, the evidence is a synthetic package.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from fixtures.package_builder import build_package_bytes
from sat_descarga_masiva.application.ports.desktop_screens import (
    Period,
    ProcessView,
    ScreenAction,
    ScreenName,
)
from sat_descarga_masiva.composition.providers.desktop import (
    DesktopScreenProvider,
    build_screen_provider,
)
from sat_descarga_masiva.composition.seed_evidence import seed
from sat_descarga_masiva.domain.model.pipeline_run import process_run_id
from sat_descarga_masiva.domain.model.value_objects import Rfc
from support.installation import build_installation

RFC = "AAA010101AAA"
NOVEMBER = Period(2026, 11)
UUID = "123E4567-E89B-12D3-A456-426614174000"


def _installation(tmp_path: Path) -> Path:
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    package = tmp_path / "evidencia.zip"
    package.write_bytes(
        build_package_bytes(("cfdi_tfd_4_0.xml",), fecha="2026-11-05T10:00:00", uuid=UUID)
    )
    assert seed(root, RFC, package, period="2026-11") >= 1
    return root


def _provider(tmp_path: Path, root: Path) -> DesktopScreenProvider:
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        settings_path=tmp_path / "instalacion" / "configuracion.conf",
        data_root=root,
    )
    assert isinstance(provider, DesktopScreenProvider)
    return provider


def _run(provider: DesktopScreenProvider) -> None:
    view = provider.query(ScreenName.PROCESS)
    assert isinstance(view, ProcessView)
    assert view.available is True, view.detail
    started = provider.perform(ScreenName.PROCESS, ScreenAction.RUN, period=NOVEMBER)
    assert started.accepted is True
    deadline = time.monotonic() + 60.0
    while provider.progress.snapshot().running:
        if time.monotonic() > deadline:  # pragma: no cover - a hang, not a failure
            raise AssertionError("the run never finished")
        time.sleep(0.01)


def _run_row(root: Path) -> dict[str, object]:
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT status, failed_stage, per_stage_json FROM pipeline_runs WHERE run_id = ?",
            (process_run_id(Rfc(RFC), "2026-11"),),
        ).fetchone()
    assert row is not None, "the attempt was recorded before the stage ran"
    return {
        "status": row["status"],
        "failed_stage": row["failed_stage"],
        "per_stage": json.loads(row["per_stage_json"]),
    }


def _documents(root: Path) -> int:
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        return int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])


def test_our_own_bug_fails_the_run_and_is_not_counted_as_a_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sat_descarga_masiva.infrastructure.fiscal import satcfdi_fiscal_parser as module

    def boom(value: object | None) -> str | None:
        raise ValueError("bug en _text")

    monkeypatch.setattr(module, "_text", boom)
    root = _installation(tmp_path)
    provider = _provider(tmp_path, root)
    try:
        _run(provider)

        report = provider.progress.report
        assert report is not None
        # The provider does not classify a defect itself: it reports that the operation failed
        # and the *run row* carries the §7 facts (status, stage), which is asserted next. A
        # document outcome would arrive here as a status; a defect arrives as ``None``.
        assert report.accepted is False
        assert report.detail == "operation_failed"
        assert report.status is None
        assert report.stages == ()

        row = _run_row(root)
        assert row["status"] == "failed"
        assert row["failed_stage"] == "fiscal"
        stages = row["per_stage"]
        assert isinstance(stages, list)
        assert [stage["stage"] for stage in stages] == ["fiscal"], "no accounting, export or DIOT"
        # A defect's report carries no document counters: nothing was parsed, quarantined or
        # counted failed — the message is the fact.
        assert stages[0]["counts"] in ([], ())
        assert "bug en _text" in stages[0]["message"]

        assert _documents(root) == 0, "the defect happened before anything was persisted"
    finally:
        provider.close()
