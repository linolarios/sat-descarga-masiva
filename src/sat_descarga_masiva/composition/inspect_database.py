"""Inspect (and, on request, reset) a development database — the supported way to ask.

``[V]`` checks the *installation*; it does not audit the file. What this answers is the
question a developer actually has when a screen shows something they cannot explain: *which
tables hold rows nobody points at, and does any of it matter?* The classification is
``infrastructure/persistence/integrity.py``'s, and it matters more than the counts:

- ``historical`` references to a run a pre-M7 overwrite destroyed are **expected**. They belong
  to the right taxpayer and the documents are valid; deleting them to "clean up" would delete
  evidence;
- ``broken`` references (a journal leg with no entry, a flag closing a flag that is not there)
  cannot be produced by this application, so they mean the file was edited or truncated;
- ``unknown_taxpayer`` rows simply belong to a folder the data root does not hold, which is why a
  launch can find no taxpayer while the database still has rows.

Usage::

    python -m sat_descarga_masiva.composition.inspect_database --data-root ~/datos
    python -m sat_descarga_masiva.composition.inspect_database --data-root ~/datos --reset --yes

Exit codes: ``0`` when nothing is broken, ``1`` when something is, ``2`` on a bad invocation.
``--reset`` removes the database **file** and prints what it removed; it never touches
``source/``, ``identidad/``, ``mappings/`` or ``output/``, and it is never part of a launch —
the application opens the database it finds and rewrites nothing (``init_schema`` is additive
and non-destructive).
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from sat_descarga_masiva.application.setup import SetupError
from sat_descarga_masiva.infrastructure.client_layout import known_clients
from sat_descarga_masiva.infrastructure.persistence.integrity import (
    BROKEN,
    STALE_SCHEMA,
    Finding,
    IntegrityReport,
    inspect_database,
)
from sat_descarga_masiva.infrastructure.persistence.sqlite import init_schema

__all__ = ["main", "report_lines", "reset"]

DB_FILE_NAME = "sat-descarga.sqlite3"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="inspect_database",
        description="Report dangling references in a sat-descarga database (§4, §7).",
    )
    parser.add_argument("--data-root", required=True, type=Path, help="the folder that holds /data")
    parser.add_argument(
        "--database",
        type=Path,
        default=None,
        help=f"the database file (default: <data-root>/{DB_FILE_NAME})",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="delete the database file (dev data only) — needs --yes",
    )
    parser.add_argument("--yes", action="store_true", help="confirm --reset")
    args = parser.parse_args(argv)

    root: Path = args.data_root.expanduser()
    if not root.is_dir():
        print(f"inspect: {root} is not a directory", file=sys.stderr)
        return 2
    database: Path = args.database.expanduser() if args.database else root / DB_FILE_NAME

    if args.reset:
        return reset(database, confirmed=args.yes)

    if not database.is_file():
        print(f"inspect: no database at {database.name} — nothing recorded, nothing to report")
        return 0
    report = _inspect(database, root)
    for line in report_lines(report):
        print(line)
    return 0 if report.clean else 1


def reset(database: Path, *, confirmed: bool) -> int:
    """Delete the database file, and only that file, once somebody has said ``--yes``."""
    if not confirmed:
        print("inspect: --reset needs --yes (it deletes data)", file=sys.stderr)
        return 2
    if not database.is_file():
        print(f"inspect: no database at {database.name} — nothing to remove")
        return 0
    try:
        database.unlink()
    except OSError as exc:
        print(f"inspect: could not remove {database.name}: {exc}", file=sys.stderr)
        return 2
    print(f"removed {database.name}: the next launch creates an empty one")
    print(
        "kept: source/ (raw packages and extracted XMLs), identidad/ (the constancia), "
        "mappings/ (the chart) and output/ (the reports)"
    )
    return 0


def _inspect(database: Path, root: Path) -> IntegrityReport:
    """The report for one file, against the taxpayers this root holds.

    ``init_schema`` is additive *and* refuses a file from before the composite key, so it is
    asked first and its refusal is turned into a finding: the whole point of this tool is to
    diagnose a database, and raising on the very file that needs diagnosing would be the
    "no such column" error one layer up.
    """
    conn = sqlite3.connect(database)
    try:
        try:
            init_schema(conn)  # additive: a pre-M2 file gains its missing columns
        except SetupError as stale:
            return IntegrityReport(findings=(_stale_finding(stale),))
        return inspect_database(conn, known_taxpayers=known_clients(root))
    finally:
        conn.close()


def _stale_finding(error: SetupError) -> Finding:
    """The refusal as the one finding it is: a shape this build cannot read."""
    return Finding(
        reference=STALE_SCHEMA,
        table="documents",
        column="contributor_rfc",
        references="schema v7's composite key",
        rows=0,
        examples=(error.detail,),
    )


def report_lines(report: IntegrityReport) -> tuple[str, ...]:
    """The report as text, ``historical`` first, then what can actually be wrong."""
    if not report.findings:
        return ("inspect: no dangling references",)
    lines: list[str] = []
    for finding in report.findings:
        verdict = "BROKEN" if finding.reference is BROKEN else str(finding.reference)
        examples = f" e.g. {', '.join(finding.examples)}" if finding.examples else ""
        lines.append(
            f"{verdict:<17} {finding.table}.{finding.column} -> {finding.references}: "
            f"{finding.rows} row(s){examples}"
        )
    stale = [finding for finding in report.findings if finding.reference is STALE_SCHEMA]
    if stale:
        lines.append(
            "inspect: this file predates schema v7 (documents were keyed by uuid alone), so this "
            "build cannot read its rows. Nothing here is repaired in place — the file is "
            "development data and the evidence lives on disk beside it. Reset it: "
            "--reset --yes (it removes only the database file)."
        )
    elif report.clean:
        lines.append(
            "inspect: nothing broken — `historical` rows reference a run a pre-M7 overwrite "
            "destroyed and are expected; `unknown_taxpayer` rows belong to folders this root "
            "does not hold. Delete the database file (--reset --yes) only if you want a clean "
            "development file; it is never necessary."
        )
    else:
        lines.append(
            "inspect: something is broken. This application cannot write these rows, so the "
            "file was edited, truncated or written by something else. Back it up, then reset: "
            "--reset --yes"
        )
    return tuple(lines)


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
