"""The downloader's flow: what it asks, what it issues, and what it answers (§7b).

Driven through ``main`` with an injected runtime (a recorded console, a string stream)
and an injected builder, so the whole interactive path runs without a FIEL, a network
or a terminal. The engine itself is proven elsewhere; what these tests pin is that this
binary asks the right questions in the right order, loops month × direction exactly
once each, and returns an exit code the caller can act on.
"""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

import pytest
from rich.console import Console

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.cli import descargar
from sat_descarga_masiva.cli.clock import local_now
from sat_descarga_masiva.cli.descargar import (
    EXIT_INCOMPLETE,
    EXIT_OK,
    EXIT_USAGE,
    _months,
    _password,
    main,
)
from sat_descarga_masiva.cli.main import Runtime
from sat_descarga_masiva.domain.enums.catalog import Direction, DocumentStatus
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.errors import AuthenticationError
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import DownloadOutcome
from sat_descarga_masiva.domain.model.value_objects import Period, RequestId
from sat_descarga_masiva.facade.client import IngestRun

RFC = "AAA010101AAA"
OTHER = "BBB010101BBB"
RID = RequestId("4e80345d-917f-40bb-a98f-4a73939353c5")


# --- doubles -------------------------------------------------------------------


class _FakeClient:
    """Records the queries it was asked and answers one classification for each."""

    def __init__(
        self,
        classification: ErrorClassification = ErrorClassification.OK,
        *,
        raises: Exception | None = None,
    ) -> None:
        self.queries: list[DownloadQuery] = []
        self._classification = classification
        self._raises = raises

    def download_and_ingest_run(self, query: DownloadQuery) -> IngestRun:
        self.queries.append(query)
        if self._raises is not None:
            raise self._raises
        return IngestRun(
            outcome=DownloadOutcome(
                request_id=RID,
                state=RequestState.COMPLETED,
                classification=self._classification,
                batches=(),
            ),
            artifacts=(),
            extracted=(),
        )


def _builder(client: _FakeClient, captured: dict[str, object]):
    def build(**kwargs: object) -> _FakeClient:
        captured.update(kwargs)
        return client

    return build


def _runtime(stdin: str) -> tuple[Runtime, io.StringIO]:
    stream = io.StringIO()
    console = Console(file=stream, width=120, color_system=None)
    runtime = Runtime(console=console, stdin=io.StringIO(stdin), clock=local_now, version="0.1.0")
    return runtime, stream


def _client(root: Path, rfc: str = RFC) -> Path:
    """A client folder and its identity folder, without any certificate bytes."""
    identity = root / rfc / "identidad"
    identity.mkdir(parents=True)
    return identity


def _run(
    argv: list[str],
    *,
    stdin: str = "",
    client: _FakeClient | None = None,
) -> tuple[int, str, _FakeClient, dict[str, object]]:
    active = client if client is not None else _FakeClient()
    captured: dict[str, object] = {}
    runtime, stream = _runtime(stdin)
    code = main(argv, runtime=runtime, build=_builder(active, captured))
    return code, stream.getvalue(), active, captured


# --- the loop ------------------------------------------------------------------


def test_one_month_runs_both_directions_in_a_fixed_order(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    code, out, client, captured = _run(["--data-root", str(tmp_path)], stdin="2025-01\n2025-01\n")

    assert code == EXIT_OK
    assert [query.direction for query in client.queries] == [
        Direction.EMITIDOS,
        Direction.RECIBIDOS,
    ]
    assert captured["taxpayer"] == RFC
    assert captured["environment"] == "produccion"
    assert "contribuyente: AAA010101AAA" in out


def test_every_month_of_an_inclusive_range_is_issued_once_per_direction(
    tmp_path: Path,
) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    code, _out, client, _captured = _run(["--data-root", str(tmp_path)], stdin="2025-01\n2025-03\n")

    assert code == EXIT_OK
    assert len(client.queries) == 6  # 3 months x 2 directions
    assert [query.date_range.start.month for query in client.queries] == [1, 1, 2, 2, 3, 3]


def test_the_query_covers_the_whole_month_and_asks_only_for_vigentes(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    _code, _out, client, _captured = _run(
        ["--data-root", str(tmp_path)], stdin="2024-02\n2024-02\n"
    )

    query = client.queries[0]
    assert query.date_range.start == datetime(2024, 2, 1)
    assert query.date_range.end == datetime(2024, 2, 29, 23, 59, 59)  # leap year
    # código 301: SAT does not deliver cancelled CFDIs as XML, so "todos" is not a choice.
    assert query.document_status is DocumentStatus.VIGENTE
    assert query.rfc_solicitante.value == RFC


def test_several_taxpayers_are_numbered_and_the_answer_is_honoured(tmp_path: Path) -> None:
    _client(tmp_path, RFC)
    (_client(tmp_path, OTHER) / f"{OTHER}.clave.txt").write_text("clave2", encoding="utf-8")

    code, out, client, captured = _run(
        ["--data-root", str(tmp_path)], stdin="2\n2025-01\n2025-01\n"
    )

    assert code == EXIT_OK
    assert "1. AAA010101AAA" in out
    assert "2. BBB010101BBB" in out
    assert captured["taxpayer"] == OTHER
    assert client.queries[0].rfc_solicitante.value == OTHER


def test_a_number_outside_the_list_is_reasked(tmp_path: Path) -> None:
    (_client(tmp_path, RFC) / f"{RFC}.clave.txt").write_text("clave1", encoding="utf-8")
    _client(tmp_path, OTHER)

    code, out, _client_double, captured = _run(
        ["--data-root", str(tmp_path)], stdin="0\n1\n2025-01\n2025-01\n"
    )

    assert code == EXIT_OK
    assert "número fuera de la lista" in out
    assert captured["taxpayer"] == RFC


def test_a_single_taxpayer_is_chosen_without_asking_for_a_number(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    code, out, _client_double, _captured = _run(
        ["--data-root", str(tmp_path)], stdin="2025-01\n2025-01\n"
    )

    assert code == EXIT_OK
    assert "Número de contribuyente" not in out


def test_a_malformed_month_is_reasked_with_an_example(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    code, out, client, _captured = _run(
        ["--data-root", str(tmp_path)], stdin="2025-1\n2025-01\n2025-01\n"
    )

    assert code == EXIT_OK
    assert "se espera AAAA-MM" in out
    assert len(client.queries) == 2


def test_a_reversed_range_is_refused_and_reasked(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    code, out, client, _captured = _run(
        ["--data-root", str(tmp_path)], stdin="2025-03\n2025-01\n2025-03\n"
    )

    assert code == EXIT_OK
    assert "el último mes es anterior al primero" in out
    assert len(client.queries) == 2  # one month, two directions


# --- the password --------------------------------------------------------------


def _theme():
    from sat_descarga_masiva.cli.theme import default_theme  # local: one use

    return default_theme(color_system=None, unicode=False)


def test_the_clave_file_keeps_leading_and_trailing_spaces(tmp_path: Path) -> None:
    """``.strip()`` would corrupt a FIEL password that really starts or ends with a space."""
    identity = _client(tmp_path)
    (identity / f"{RFC}.clave.txt").write_text("  clave con espacios  \r\n", encoding="utf-8")
    runtime, _stream = _runtime("")

    value = _password(tmp_path, RFC, console=runtime.console, theme=_theme(), is_terminal=False)

    assert value == "  clave con espacios  "


def test_an_empty_clave_file_is_refused(tmp_path: Path) -> None:
    identity = _client(tmp_path)
    (identity / f"{RFC}.clave.txt").write_text("\r\n", encoding="utf-8")

    code, out, client, _captured = _run(["--data-root", str(tmp_path)], stdin="2025-01\n2025-01\n")

    assert code == EXIT_USAGE
    assert client.queries == []
    assert "está vacía" in out


def test_the_password_is_prompted_when_no_file_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client(tmp_path)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "desde-terminal")
    runtime, _stream = _runtime("")

    value = _password(tmp_path, RFC, console=runtime.console, theme=_theme(), is_terminal=True)

    assert value == "desde-terminal"


def test_no_file_and_no_terminal_refuses_instead_of_hanging(tmp_path: Path) -> None:
    _client(tmp_path)

    code, out, client, _captured = _run(["--data-root", str(tmp_path)], stdin="2025-01\n2025-01\n")

    assert code == EXIT_USAGE
    assert client.queries == []
    assert "no hay terminal" in out


# --- exit codes ----------------------------------------------------------------


def test_a_pending_classification_makes_the_run_incomplete(tmp_path: Path) -> None:
    """Evidence was preserved; the range did not finish — exit 1, and keep going."""
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")
    pending = _FakeClient(ErrorClassification.QUOTA_WAIT)

    code, out, client, _captured = _run(
        ["--data-root", str(tmp_path)], stdin="2025-01\n2025-01\n", client=pending
    )

    assert code == EXIT_INCOMPLETE
    assert len(client.queries) == 2  # the second direction still ran
    assert "descarga pendiente" in out


def test_a_local_setup_failure_is_a_usage_error(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    def build(**kwargs: object) -> _FakeClient:
        raise SetupError(
            "el certificado está vencido",
            problem=SetupProblem.CERTIFICATE_EXPIRED,
            detail="venció: 2020-01-01",
        )

    runtime, stream = _runtime("2025-01\n2025-01\n")
    code = main(["--data-root", str(tmp_path)], runtime=runtime, build=build)

    assert code == EXIT_USAGE
    assert "venció: 2020-01-01" in stream.getvalue()


def test_a_sat_failure_stops_with_incomplete_not_usage(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")
    failing = _FakeClient(raises=AuthenticationError("SAT rejected the credentials"))

    code, out, _client_double, _captured = _run(
        ["--data-root", str(tmp_path)], stdin="2025-01\n2025-01\n", client=failing
    )

    assert code == EXIT_INCOMPLETE
    assert "credenciales rechazadas por el SAT" in out


def test_end_of_input_is_a_refusal_not_a_spin(tmp_path: Path) -> None:
    _client(tmp_path, RFC)
    _client(tmp_path, OTHER)  # two clients, so the run has to ask

    code, out, client, _captured = _run(["--data-root", str(tmp_path)])

    assert code == EXIT_USAGE
    assert client.queries == []
    assert "entrada terminada" in out


def test_a_missing_data_root_is_refused(tmp_path: Path) -> None:
    code, out, _client_double, _captured = _run(["--data-root", str(tmp_path / "nope")])

    assert code == EXIT_USAGE
    assert "no existe la carpeta de datos" in out


# --- the scripted mode ---------------------------------------------------------


def test_the_scripted_mode_asks_nothing(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    code, out, client, captured = _run(
        ["--data-root", str(tmp_path), "--rfc", RFC, "--desde", "2025-01", "--hasta", "2025-02"]
    )

    assert code == EXIT_OK
    assert len(client.queries) == 4  # 2 months x 2 directions
    assert "Número de contribuyente" not in out
    assert "Primer mes" not in out
    assert "Presione ENTER" not in out  # the pause belongs to a double-click, not this run
    assert captured["password"] == "secreto"


def test_the_scripted_mode_reaches_the_test_service_only_when_named(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    _code, _out, _client_double, captured = _run(
        [
            "--data-root",
            str(tmp_path),
            "--rfc",
            RFC,
            "--desde",
            "2025-01",
            "--hasta",
            "2025-01",
            "--ambiente",
            "pruebas",
        ]
    )

    assert captured["environment"] == "pruebas"


def test_an_unknown_taxpayer_names_the_ones_that_exist(tmp_path: Path) -> None:
    (_client(tmp_path) / f"{RFC}.clave.txt").write_text("secreto", encoding="utf-8")

    code, out, client, _captured = _run(
        ["--data-root", str(tmp_path), "--rfc", OTHER, "--desde", "2025-01", "--hasta", "2025-01"]
    )

    assert code == EXIT_USAGE
    assert client.queries == []
    assert RFC in out


# --- help, version, months -----------------------------------------------------


def test_help_lists_the_flags_this_binary_parses() -> None:
    code, out, _client_double, _captured = _run(["--help"])

    assert code == EXIT_OK
    for flag in ("--data-root", "--rfc", "--desde", "--hasta", "--ambiente"):
        assert flag in out


def test_version_prints_the_injected_version() -> None:
    code, out, _client_double, _captured = _run(["--version"])

    assert code == EXIT_OK
    assert "0.1.0" in out


def test_months_span_a_year_boundary_inclusively() -> None:
    months = _months(Period("2024-11"), Period("2025-02"))

    assert [period.value for period in months] == ["2024-11", "2024-12", "2025-01", "2025-02"]


# --- the pause after a double-click --------------------------------------------


class _Tty(io.StringIO):
    """A stream that claims to be a terminal — a double-click's stdin, not a pipe."""

    def isatty(self) -> bool:
        return True


def _record_input(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Capture every ``input`` prompt instead of waiting for a person."""
    prompts: list[str] = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return ""

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts


def _freeze(monkeypatch: pytest.MonkeyPatch, argv: list[str], stdin: io.StringIO) -> None:
    """Pretend to be the frozen executable, started this way, with this stdin."""
    monkeypatch.setattr(descargar.sys, "frozen", True, raising=False)
    monkeypatch.setattr(descargar.sys, "argv", argv)
    monkeypatch.setattr(descargar.sys, "stdin", stdin)


def test_argument_mode_never_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run with argv was started by something that reads the exit code, so it must not block.

    This is the CI step that runs the executable with a partial argv on a real terminal:
    an ENTER prompt there would hang the job instead of failing it.
    """
    _freeze(
        monkeypatch,
        ["SAT-Descargar.exe", "--rfc", RFC, "--desde", "2025-01"],
        _Tty(),
    )
    monkeypatch.setattr(descargar, "main", lambda: EXIT_USAGE)
    prompts = _record_input(monkeypatch)

    assert descargar.run() == EXIT_USAGE
    assert prompts == []


def test_a_double_click_pauses_so_the_summary_can_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze(monkeypatch, ["SAT-Descargar.exe"], _Tty())
    monkeypatch.setattr(descargar, "main", lambda: EXIT_USAGE)
    prompts = _record_input(monkeypatch)

    assert descargar.run() == EXIT_USAGE
    assert prompts == ["Presione ENTER para cerrar…"]


def test_a_frozen_run_without_a_terminal_never_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """No argv, but stdin is a pipe (`"" | & $exe`): refuse and exit, never wait.

    The no-installation CI step takes exactly this path — the one case that could reach
    the pause — so a pipe there has to be enough to skip it.
    """
    _freeze(monkeypatch, ["SAT-Descargar.exe"], io.StringIO())
    monkeypatch.setattr(descargar, "main", lambda: EXIT_USAGE)
    prompts = _record_input(monkeypatch)

    assert descargar.run() == EXIT_USAGE
    assert prompts == []


def test_a_source_run_does_not_pause_even_on_a_double_click(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not frozen: the terminal that ran it is still there, so nothing is lost by closing."""
    monkeypatch.setattr(descargar.sys, "argv", ["python -m sat_descarga_masiva.cli.descargar"])
    monkeypatch.setattr(descargar.sys, "stdin", _Tty())
    monkeypatch.setattr(descargar, "main", lambda: EXIT_OK)
    prompts = _record_input(monkeypatch)

    assert descargar.run() == EXIT_OK
    assert prompts == []
