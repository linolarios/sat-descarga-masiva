"""Acceptance: a CFDI whose date cannot be read never becomes a posting (§8a, §7, §8).

The question this answers is narrow and load-bearing: the period filter *keeps* a document it
cannot date (``undated``), so what stops it from reaching the ledger? Two independent things,
and this module pins both on the real adapters:

- the parser refuses a CFDI whose header ``Fecha`` is missing or unparsable, so such a document
  is counted ``failed`` by the fiscal stage and never becomes a projection at all. §7 requires
  exactly that shape: one malformed document is counted and the batch continues — it must not
  abort the run (the adapter translates satcfdi's ``KeyError``/``ValueError`` into
  ``XmlParseError`` for this reason);
- and even a document the parser *does* accept with ``fecha=None`` (a different parser, or a
  future one) cannot post: §8a/fiscal-document-fecha's date is part of the entry key, so the
  accounting layer refuses it with ``entry is None`` and a ``MISSING_SOURCE_FIELD`` flag
  (``tests/unit/test_m3_accounting_use_case.py::test_a11_…``). ``POSTED`` cannot even be
  constructed without an entry, so there is no route around it.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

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
from support.installation import build_installation

RFC = "AAA010101AAA"
NOVEMBER = Period(2026, 11)
#: The document the month can date, and the one it cannot.
DATED = "123E4567-E89B-12D3-A456-426614174000"
UNDATABLE = "4E80345D-917F-40BB-A98F-4A73939353C5"


def _seed(root: Path, *, uuid: str, fecha: str) -> None:
    package = root.parent / f"evidencia-{uuid[:8]}.zip"
    package.write_bytes(build_package_bytes(("cfdi_tfd_4_0.xml",), fecha=fecha, uuid=uuid))
    assert seed(root, RFC, package, period="2026-11") >= 1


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


def _journal_source_uuids(root: Path) -> set[str]:
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        return {row[0] for row in conn.execute("SELECT source_uuid FROM journal_entries")}


def _document_uuids(root: Path) -> set[str]:
    with sqlite3.connect(root / "sat-descarga.sqlite3") as conn:
        return {row[0] for row in conn.execute("SELECT uuid FROM documents")}


def test_an_undatable_cfdi_is_counted_failed_and_never_posted(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC, evidence=False)
    _seed(root, uuid=DATED, fecha="2026-11-05T10:00:00")
    _seed(root, uuid=UNDATABLE, fecha="2026-13-45T99:99:99")  # a date no calendar has

    provider = _provider(tmp_path, root)
    try:
        _run(provider)

        report = provider.progress.report
        assert report is not None
        fiscal = next(stage for stage in report.stages if stage.stage == "fiscal")
        counts = dict(fiscal.counts)
        assert counts["parsed"] == 1, "the dated document became a projection"
        assert counts["failed"] == 1, "the undatable one is a counted document fault"
        assert counts["out_of_period"] == 0
        assert "not readable" in (fiscal.message or ""), "the reason travels with the count"

        # §7: one malformed document does not abort the run — the month is still reported.
        assert report.status == "completed"
        assert report.documents == 1

        # And it is nowhere near the ledger.
        assert _journal_source_uuids(root) == {DATED}
        assert _document_uuids(root) == {DATED}, "no projection row, so nothing to account"
        assert report.stages and [stage.stage for stage in report.stages] == [
            "onboarding",
            "fiscal",
            "accounting",
            "export",
            "diot",
        ]
        accounting = next(stage for stage in report.stages if stage.stage == "accounting")
        counts = dict(accounting.counts)
        # One keyed entry and nothing else: ``posted`` may be 0 because the fixture's sello does
        # not verify (a review flag keeps it PROPOSED), and that distinction is §8's business —
        # what matters here is that only the dated document produced an entry at all.
        assert counts["postings"] == 1
        assert counts["refused"] == 0
    finally:
        provider.close()
