"""Orphan-data diagnosis: what a dangling reference means, and what may not be deleted (§4, §7).

The report that started this was "the application says the database has orphan data". It does
not — no screen audits the file — so the first task was to make the condition *nameable*. It is
SQLite holding a reference to a parent that is not there (foreign keys are not enforced in this
repository, by the M2-E convention), and there are three kinds:

- a document or job citing a **run** the database no longer has. §7's own history explains it:
  before M7 a run id was ``process-YYYY-MM``, so two clients in one month shared a primary key
  and the second overwrote the first. ``upgrade_run_identities`` deliberately leaves the
  survivor's dependents pointing at the lost id — "a dangling reference to the right taxpayer is
  the honest outcome". **Expected, and not something to delete**: those documents are the
  evidence that run produced;
- a journal leg, a posting snapshot, a closing flag or a profile's obligations without their
  parent. No writer in this repository can produce that, so the file was edited or truncated:
  **genuinely broken**;
- rows whose taxpayer has no folder under the data root: **informational** — it explains a launch
  that finds no taxpayer while the file still has rows.

And the cleanup rule the task is explicit about: the *database* is disposable development data,
the *evidence* is not. So the one destructive operation removes the database file, on request,
with ``--yes``, and never at startup.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.composition.inspect_database import main, report_lines, reset
from sat_descarga_masiva.composition.providers.desktop import build_screen_provider
from sat_descarga_masiva.infrastructure.persistence.integrity import (
    IntegrityReport,
    ReferenceClass,
    inspect_database,
)
from sat_descarga_masiva.infrastructure.persistence.sqlite import init_schema
from support.installation import build_installation

RFC = "AAA010101AAA"
DB = "sat-descarga.sqlite3"


def _database(root: Path) -> sqlite3.Connection:
    root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(root / DB)
    init_schema(conn)
    return conn


def _document(conn: sqlite3.Connection, uuid: str, *, run_id: str | None) -> None:
    conn.execute(
        "INSERT INTO documents (contributor_rfc, uuid, perspective, tipo, version, moneda,"
        " emisor_rfc, receptor_rfc, source_hash, first_seen_at, last_seen_at, last_run_id)"
        " VALUES (?,?,'RECIBIDO','I','4.0','MXN','BBB010101BBB',?,?,?,?,?)",
        (RFC, uuid, RFC, "a" * 64, "2026-11-01", "2026-11-01", run_id),
    )
    conn.commit()


def _classes(report: IntegrityReport) -> dict[ReferenceClass, list[str]]:
    found: dict[ReferenceClass, list[str]] = {}
    for finding in report.findings:
        found.setdefault(finding.reference, []).append(f"{finding.table}.{finding.column}")
    return found


def _orphan_leg(conn: sqlite3.Connection) -> None:
    """A journal leg whose entry was never written: a row this application cannot produce."""
    conn.execute(
        "INSERT INTO journal_lines (entry_key, ordinal, line_key, account_role, side,"
        " amount, resolved_account) VALUES ('orphan','0','leg-0','gasto','D','10.00','601')"
    )
    conn.commit()


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Every table's row count — what inspection must not change, whatever it finds."""
    tables = [
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        if not row[0].startswith("sqlite_")
    ]
    return {
        table: int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]) for table in tables
    }


# --- the three classes ------------------------------------------------------


def test_a_document_citing_a_missing_run_is_historical_and_not_broken(tmp_path: Path) -> None:
    """The pre-M7 overwrite's leftovers: the right taxpayer, the lost run row (§7)."""
    conn = _database(tmp_path)
    try:
        _document(conn, "u-1", run_id="process-2026-11")
        report = inspect_database(conn, known_taxpayers=(RFC,))

        assert "documents.last_run_id" in _classes(report)[ReferenceClass.HISTORICAL]
        assert report.clean is True, "a missing run row does not make the document invalid"
        assert report.broken == ()

        # Recognised as legitimate *and left alone*: the document is the evidence that run
        # produced, and inspection is a read (``inspect_database`` never wrote).
        kept = conn.execute(
            "SELECT contributor_rfc, last_run_id FROM documents WHERE uuid = 'u-1'"
        ).fetchone()
        assert kept is not None, "inspection deleted the row it had just called legitimate"
        assert tuple(kept) == (RFC, "process-2026-11")
    finally:
        conn.close()


def test_a_journal_leg_without_its_entry_is_broken(tmp_path: Path) -> None:
    """No writer here can produce this, so the file is not the one we wrote."""
    conn = _database(tmp_path)
    try:
        _orphan_leg(conn)
        report = inspect_database(conn, known_taxpayers=(RFC,))

        assert "journal_lines.entry_key" in _classes(report)[ReferenceClass.BROKEN]
        assert report.clean is False
    finally:
        conn.close()


def test_a_flag_closing_a_flag_that_is_not_there_is_broken(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    try:
        conn.execute(
            "INSERT INTO review_flags (subject_kind, subject_id, flag_type, reason, state,"
            " occurred_at, closes_flag_id) VALUES ('DOCUMENT','u-1','CFDI_SIGNATURE','x','CLOSED',"
            "'2026-11-01', 99)"
        )
        conn.commit()
        report = inspect_database(conn, known_taxpayers=(RFC,))

        assert "review_flags.closes_flag_id" in _classes(report)[ReferenceClass.BROKEN]
    finally:
        conn.close()


def test_rows_of_a_taxpayer_with_no_folder_are_only_informational(tmp_path: Path) -> None:
    """Not invalid: the folder may be elsewhere. It explains an empty header, not a defect."""
    conn = _database(tmp_path)
    try:
        _document(conn, "u-1", run_id=None)
        report = inspect_database(conn, known_taxpayers=())

        assert "documents.contributor_rfc" in _classes(report)[ReferenceClass.UNKNOWN_TAXPAYER]
        assert report.clean is True
    finally:
        conn.close()


def test_a_clean_database_reports_nothing(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    try:
        report = inspect_database(conn, known_taxpayers=(RFC,))

        assert report.findings == ()
        assert report.clean is True
        assert report_lines(report) == ("inspect: no dangling references",)
    finally:
        conn.close()


def test_inspecting_a_clean_database_removes_no_rows(tmp_path: Path) -> None:
    """A sound file classifies as sound — and inspection is a read, so nothing may vanish."""
    conn = _database(tmp_path)
    try:
        _document(conn, "u-1", run_id=None)
        before = _counts(conn)

        report = inspect_database(conn, known_taxpayers=(RFC,))

        assert report.clean is True
        assert before["documents"] == 1, "the fixture really has a row to lose"
        assert _counts(conn) == before
    finally:
        conn.close()


def test_inspecting_a_broken_database_removes_no_rows_either(tmp_path: Path) -> None:
    """Broken is a *diagnosis*, not a licence to delete: the honest record of an edited file is
    the file itself, and a repository that "repaired" it would erase the only evidence of what
    happened (§4; §8: a fact is written once and never erased)."""
    conn = _database(tmp_path)
    try:
        _document(conn, "u-1", run_id=None)
        _orphan_leg(conn)
        before = _counts(conn)

        report = inspect_database(conn, known_taxpayers=(RFC,))

        assert report.clean is False
        assert "journal_lines.entry_key" in _classes(report)[ReferenceClass.BROKEN]
        assert _counts(conn) == before
        kept = conn.execute(
            "SELECT entry_key FROM journal_lines WHERE entry_key = 'orphan'"
        ).fetchone()
        assert kept is not None and tuple(kept) == ("orphan",)
    finally:
        conn.close()


# --- what the tool says, and what it refuses to do --------------------------


def test_the_report_says_what_to_do_about_each_class(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    try:
        _document(conn, "u-1", run_id="process-2026-11")
        _orphan_leg(conn)
        lines = report_lines(inspect_database(conn, known_taxpayers=(RFC,)))

        assert any(line.startswith("historical") for line in lines)
        assert any(line.startswith("BROKEN") for line in lines)
        assert lines[-1].startswith("inspect: something is broken")
    finally:
        conn.close()


def test_reset_needs_a_confirmation_and_removes_only_the_database(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC)
    (root / DB).write_bytes(b"not a database")  # a junk file the tool must not touch unasked

    assert reset(root / DB, confirmed=False) == 2
    assert (root / DB).is_file()

    assert reset(root / DB, confirmed=True) == 0
    assert not (root / DB).exists()
    # The evidence is what must survive: the folder, the package and the extracted XMLs.
    assert any((root / RFC / "source" / "raw").glob("*.zip"))
    assert any((root / RFC / "source").glob("extracted/**/*.xml"))
    assert (root / RFC / "identidad" / "constancia_situacion_fiscal.pdf").is_file()
    assert (root / "mappings" / f"{RFC}.yaml").is_file()


def test_the_command_reports_a_clean_file_and_exits_zero(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC)
    _database(root).close()

    assert main(["--data-root", str(root)]) == 0


def test_the_command_exits_non_zero_when_something_is_broken(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC)
    conn = _database(root)
    try:
        _orphan_leg(conn)
    finally:
        conn.close()

    assert main(["--data-root", str(root)]) == 1


def test_the_command_refuses_a_root_that_does_not_exist(tmp_path: Path) -> None:
    assert main(["--data-root", str(tmp_path / "nope")]) == 2


def test_a_missing_database_is_not_an_error(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    root.mkdir()

    assert main(["--data-root", str(root)]) == 0


# --- and the launch never does any of this ----------------------------------


def test_opening_a_damaged_database_deletes_nothing(tmp_path: Path) -> None:
    """No reset on startup: ``init_schema`` is additive, and rows it cannot explain stay."""
    root = tmp_path / "datos"
    build_installation(root, RFC)
    conn = _database(root)
    try:
        _orphan_leg(conn)
    finally:
        conn.close()

    reopened = sqlite3.connect(root / DB)
    try:
        init_schema(reopened)  # what a launch does
        rows = reopened.execute("SELECT COUNT(*) FROM journal_lines").fetchone()[0]
    finally:
        reopened.close()

    assert rows == 1, "the launch neither repaired nor deleted the row"
    assert (root / DB).is_file()


def test_reset_alone_is_refused_by_the_command(tmp_path: Path) -> None:
    root = tmp_path / "datos"
    build_installation(root, RFC)
    (root / DB).write_bytes(b"x")

    assert main(["--data-root", str(root), "--reset"]) == 2
    assert (root / DB).is_file()


# --- the database this build cannot read at all (the "orphan data" reconciliation) ---


def _pre_composite_key_database(root: Path) -> Path:
    """A file from before the composite key: ``documents`` keyed by ``uuid`` alone, stamped v6.

    That is what a developer's leftover database looks like after this milestone: the rows are
    there, and the current build cannot address them, because every read filters on
    ``contributor_rfc``.
    """
    root.mkdir(parents=True, exist_ok=True)
    path = root / DB
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE documents (uuid TEXT PRIMARY KEY, perspective TEXT NOT NULL,"
        " tipo TEXT NOT NULL, version TEXT NOT NULL, moneda TEXT, emisor_rfc TEXT NOT NULL,"
        " receptor_rfc TEXT, source_hash TEXT NOT NULL, first_seen_at TEXT NOT NULL,"
        " last_seen_at TEXT NOT NULL, last_run_id TEXT)"
    )
    conn.execute(
        "INSERT INTO documents VALUES ('U1','RECIBIDO','I','4.0','MXN','BBB010101BBB',"
        "'AAA010101AAA','h','t','t','process-2026-11')"
    )
    conn.execute("PRAGMA user_version = 6")
    conn.commit()
    conn.close()
    return path


def test_the_integrity_report_names_a_file_this_build_cannot_read(tmp_path: Path) -> None:
    """The rows are not orphans — the *file* predates the composite key. Say so, don't crash."""
    _pre_composite_key_database(tmp_path)
    conn = sqlite3.connect(tmp_path / DB)
    try:
        report = inspect_database(conn, known_taxpayers=(RFC,))
    finally:
        conn.close()

    assert ReferenceClass.STALE_SCHEMA in _classes(report)
    assert report.clean is False


def test_the_command_explains_a_pre_composite_key_file_instead_of_raising(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _pre_composite_key_database(tmp_path)

    assert main(["--data-root", str(tmp_path)]) == 1

    printed = capsys.readouterr().out
    assert "stale_schema" in printed
    assert "contributor_rfc" in printed, "the report names the key this build needs"
    assert "--reset --yes" in printed, "and the one fix that is safe for a dev database"


def test_init_schema_refuses_to_stamp_a_version_it_cannot_reach(tmp_path: Path) -> None:
    """Stamping v7 on a v6-shaped file is the lie that becomes 'no such column' later."""
    path = _pre_composite_key_database(tmp_path)
    conn = sqlite3.connect(path)
    try:
        with pytest.raises(SetupError) as caught:
            init_schema(conn)

        assert caught.value.problem is SetupProblem.STALE_DATABASE
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6, "not advanced"
    finally:
        conn.close()


def test_a_launch_over_a_pre_composite_key_file_fails_with_that_error(tmp_path: Path) -> None:
    """A person gets "this database is older than the build", not "no such column"."""
    root = tmp_path / "datos"
    build_installation(root, RFC)
    _pre_composite_key_database(root)

    with pytest.raises(SetupError) as caught:
        build_screen_provider(
            workdir=tmp_path / "source", data_root=root, settings_path=tmp_path / "conf"
        ).close()

    assert caught.value.problem is SetupProblem.STALE_DATABASE
    message = str(caught.value)
    assert str(root) not in message, "B5: no host path in a message a person reads"
    assert "/" not in message
