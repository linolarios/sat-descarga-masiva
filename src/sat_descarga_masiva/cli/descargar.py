"""The standalone downloader: `SAT-Descargar` (§7b's presentation over the real engine).

One binary, two modes, and the same engine underneath either way:

- **without `--rfc`** it is a guided assistant: it shows where its data root is, lets a
  person pick the taxpayer from the folders that are actually there, asks for the
  inclusive month range, takes the FIEL password, and then does the work. This is the
  double-clicked path, so it ends by waiting for ENTER instead of vanishing;
- **with `--rfc`** it is a script: every input is a flag, nothing is asked, and the
  environment may be named. A partial set of flags is refused by
  :mod:`sat_descarga_masiva.cli.options`, never completed by a prompt.

What it does *not* do is invent a download. `ExecuteDownloadUseCase` owns the SAT
protocol, `IngestDownloadedPackageUseCase` owns §6 evidence, and the facade owns the
manifest that binds a package to the request that produced it. This module decides
four things only: which taxpayer, which months, which direction, and what to print.

Three boundaries are structural:

- **No `satcfdi` import.** The live session is built by
  :mod:`sat_descarga_masiva.composition.downloader`, imported late, exactly as
  ``packaging/windows/entry.py`` defers its launcher.
- **One console.** Every line goes through the injected ``Console``; the reporter draws
  inside it. The single exception is the FIEL password: ``getpass`` writes its own
  prompt to the terminal precisely because Rich cannot disable echo, and echoing a
  password would be worse than two surfaces.
- **Exit codes are facts about the run**, not about the mood: ``0`` finished,
  ``1`` preserved what it got but did not finish, ``2`` argv or local readiness,
  ``130`` interrupted.
"""

from __future__ import annotations

import calendar
import getpass
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Protocol

from rich.console import Console, Group
from rich.text import Text

from sat_descarga_masiva.application.ports.progress import ProgressReporter
from sat_descarga_masiva.application.setup import SetupError
from sat_descarga_masiva.cli import screen
from sat_descarga_masiva.cli.animation import resolve_animation_mode
from sat_descarga_masiva.cli.input import StreamInput
from sat_descarga_masiva.cli.main import Runtime, default_runtime, reporter_factory
from sat_descarga_masiva.cli.options import DownloadOptions, UsageError, parse_download_options
from sat_descarga_masiva.cli.rich_reporter import RichProgressReporter
from sat_descarga_masiva.cli.theme import Theme, console_supports_unicode, default_theme
from sat_descarga_masiva.cli.version import cli_version
from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification
from sat_descarga_masiva.domain.errors import SatClientError
from sat_descarga_masiva.domain.model.manifest import Manifest
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import DownloadOutcome
from sat_descarga_masiva.domain.model.source import ExtractedXml
from sat_descarga_masiva.domain.model.value_objects import DateRange, Period, Rfc

__all__ = [
    "EXIT_INCOMPLETE",
    "EXIT_INTERRUPTED",
    "EXIT_OK",
    "EXIT_USAGE",
    "main",
    "run",
]

EXIT_OK: Final = 0
"""Every month and direction reached a clean classification."""

EXIT_INCOMPLETE: Final = 1
"""Some work was retained, but at least one combination did not finish cleanly."""

EXIT_USAGE: Final = 2
"""argv, the data root or the local readiness could not be honoured."""

EXIT_INTERRUPTED: Final = 130
"""Interrupted by the user (``128 + SIGINT``), after the live region was torn down."""

DIRECTIONS: Final[tuple[Direction, ...]] = (Direction.EMITIDOS, Direction.RECIBIDOS)
"""Both sides of the ledger, in a fixed order so a rerun issues the same queries."""

_DECEMBER: Final = 12
"""The only calendar fact this module needs: the year rolls over after month 12."""

_CLEAN: Final[frozenset[ErrorClassification]] = frozenset(
    {ErrorClassification.OK, ErrorClassification.NOT_FOUND}
)
"""Classifications that mean the combination is finished — including "no CFDI" (§7)."""


class _Run(Protocol):
    """What one download+ingest run answers — the facade's ``IngestRun``, structurally.

    The CLI depends on this shape, not on ``facade.client``: a presentation layer may not
    name an adapter module, and the three facts below are canonical domain values. mypy
    still holds the real facade to it, so the two cannot drift apart silently.
    """

    @property
    def outcome(self) -> DownloadOutcome: ...

    @property
    def artifacts(self) -> tuple[Manifest, ...]: ...

    @property
    def extracted(self) -> tuple[ExtractedXml, ...]: ...


class _DownloadingClient(Protocol):
    """The one facade method this binary needs, so a test can stand in for it."""

    def download_and_ingest_run(self, query: DownloadQuery) -> _Run: ...


Builder = Callable[..., _DownloadingClient]
"""Builds a wired client; the composition root in production, a double in tests."""


class _Aborted(Exception):
    """A local refusal: a missing folder, no taxpayer, a closed stdin.

    It carries Spanish copy that is safe to show — never a password, never a
    traceback — because the caller prints ``str(self)`` and exits ``2``.
    """


@dataclass(frozen=True)
class _Job:
    """Everything a run needs once argv and the prompts have been answered."""

    data_root: Path
    taxpayer: str
    password: str
    months: tuple[Period, ...]
    environment: str


def main(
    argv: Sequence[str] | None = None,
    *,
    runtime: Runtime | None = None,
    build: Builder | None = None,
) -> int:
    """Parse, plan, run, and answer an exit code — the whole binary as one function.

    ``runtime`` and ``build`` are injectable so the entire flow can be driven offline:
    a recorded console and a string stream for the prompts, and a double for the wired
    client. Production passes neither, and then the only objects that touch a terminal
    are the ones :func:`cli.main.default_runtime` names.
    """
    active = runtime if runtime is not None else default_runtime()
    theme = default_theme(
        color_system=active.console.color_system,
        unicode=console_supports_unicode(active.console),
    )
    try:
        options = parse_download_options(sys.argv[1:] if argv is None else argv)
    except UsageError as error:
        _report_usage(active.console, theme, error)
        return EXIT_USAGE
    if options.show_help:
        active.console.print(screen.download_help_text(theme))
        return EXIT_OK
    if options.show_version:
        active.console.print(active.version)
        return EXIT_OK

    animation = resolve_animation_mode(
        no_animation=options.no_animation, is_tty=active.console.is_terminal
    )
    data_root = options.data_root if options.data_root is not None else _default_data_root()
    lines = StreamInput(active.stdin)
    try:
        job = _plan(
            options,
            data_root=data_root,
            console=active.console,
            theme=theme,
            lines=lines,
            is_terminal=active.console.is_terminal,
        )
    except _Aborted as abort:
        active.console.print(screen.notice(str(abort), theme=theme))
        return EXIT_USAGE

    reporter = reporter_factory(active.console, animation, theme)()
    try:
        with _live(reporter):
            return _run(
                job,
                reporter=reporter,
                console=active.console,
                theme=theme,
                build=build,
            )
    except KeyboardInterrupt:
        active.console.print(screen.notice("interrumpido", theme=theme))
        return EXIT_INTERRUPTED


def run() -> int:
    """The frozen entry point: :func:`main`, then hold a double-clicked window open.

    A console build launched by double-click closes the moment the process ends, taking
    the summary with it. Only a *double-click* pauses — no argv at all. A run started with
    arguments was started by something that reads the exit code (a task scheduler, a
    script, CI), and blocking it for an ENTER would turn a scheduled download into a hung
    process whose failure nobody hears about.
    """
    argv_mode = len(sys.argv[1:]) > 0
    try:
        return main()
    except KeyboardInterrupt:  # an interrupt before main()'s own handler is armed
        return EXIT_INTERRUPTED
    finally:
        if not argv_mode:
            _pause_if_frozen()


def _run(
    job: _Job,
    *,
    reporter: ProgressReporter,
    console: Console,
    theme: Theme,
    build: Builder | None,
) -> int:
    """Wire the client, walk month × direction, and report what was retained."""
    builder = build if build is not None else _default_builder()
    try:
        client = builder(
            data_root=job.data_root,
            taxpayer=job.taxpayer,
            password=job.password,
            environment=job.environment,
            progress=reporter,
            application_version=cli_version(),
        )
    except SetupError as error:
        console.print(screen.notice(_setup_message(error), theme=theme))
        return EXIT_USAGE
    console.print(
        screen.notice(f"contribuyente: {job.taxpayer} · ambiente: {job.environment}", theme=theme)
    )
    console.print(screen.notice(f"raíz de datos: {job.data_root}", theme=theme))

    packages = xmls = incomplete = 0
    try:
        for month in job.months:
            for direction in DIRECTIONS:
                console.print(
                    screen.notice(f"periodo: {month.value} · {direction.value}", theme=theme)
                )
                result = client.download_and_ingest_run(_query(month, direction, job.taxpayer))
                console.print(screen.outcome_panel(result.outcome, theme=theme))
                packages += len(result.artifacts)
                xmls += len(result.extracted)
                if result.outcome.classification not in _CLEAN:
                    incomplete += 1
    except SatClientError as error:
        # The engine's own typed failure: no message, no repr, no secret — the same
        # panel a screen would draw. Nothing more will succeed in this run.
        console.print(screen.error_panel(error, theme=theme))
        return EXIT_INCOMPLETE
    console.print(_totals(packages, xmls, job, theme=theme))
    return EXIT_OK if incomplete == 0 else EXIT_INCOMPLETE


def _plan(  # noqa: PLR0913 (each argument is a distinct input or surface)
    options: DownloadOptions,
    *,
    data_root: Path,
    console: Console,
    theme: Theme,
    lines: StreamInput,
    is_terminal: bool,
) -> _Job:
    """Turn argv and the prompts into one job, refusing before anything is downloaded.

    The order is the order a person can act on: the root exists, the taxpayer is one
    of its folders, the range is a real calendar range, and only then the password.
    Nothing here creates a folder or a database — a missing installation is reported,
    not repaired.
    """
    if not data_root.is_dir():
        raise _Aborted(f"no existe la carpeta de datos: {data_root}")
    taxpayer = (
        _scripted_taxpayer(options, data_root)
        if options.scripted
        else _choose_taxpayer(data_root, console=console, theme=theme, lines=lines)
    )
    months = (
        _months(_options_month(options, "--desde"), _options_month(options, "--hasta"))
        if options.scripted
        else _asked_months(console=console, theme=theme, lines=lines)
    )
    return _Job(
        data_root=data_root,
        taxpayer=taxpayer,
        password=_password(
            data_root,
            taxpayer,
            console=console,
            theme=theme,
            is_terminal=is_terminal,
        ),
        months=months,
        # A double-clicked run always talks to the real SAT; argv may name the test
        # service, and only argv — a prompt must never be able to spend a run there.
        environment=options.ambiente,
    )


def _scripted_taxpayer(options: DownloadOptions, data_root: Path) -> str:
    """The ``--rfc`` folder, refused here when it is not one of the root's taxpayers."""
    taxpayer = (options.rfc or "").strip().upper()
    available = _known_taxpayers(data_root)
    if taxpayer not in available:
        raise _Aborted(
            f"no existe el contribuyente {taxpayer!r} en {data_root} "
            f"(disponibles: {', '.join(available) or 'ninguno'})"
        )
    return taxpayer


def _choose_taxpayer(data_root: Path, *, console: Console, theme: Theme, lines: StreamInput) -> str:
    """The taxpayer a person picks from the folders that are really there.

    One folder is not a question, so it is chosen and said out loud; several are listed
    and numbered. An empty root explains the layout instead of showing an empty menu.
    """
    available = _known_taxpayers(data_root)
    if not available:
        raise _Aborted(
            f"no hay contribuyentes en {data_root}: se espera <RFC>/identidad/<RFC>.cer y <RFC>.key"
        )
    if len(available) == 1:
        console.print(screen.notice(f"contribuyente: {available[0]}", theme=theme))
        return available[0]
    console.print(screen.notice("contribuyentes disponibles", theme=theme))
    for index, name in enumerate(available, start=1):
        console.print(screen.notice(f"{index}. {name}", theme=theme))
    while True:
        answer = _ask("Número de contribuyente", console=console, theme=theme, lines=lines)
        try:
            position = int(answer)
        except ValueError:
            position = 0
        if 1 <= position <= len(available):
            return available[position - 1]
        console.print(screen.notice("número fuera de la lista", theme=theme))


def _asked_months(*, console: Console, theme: Theme, lines: StreamInput) -> tuple[Period, ...]:
    """Ask for both month ends, re-prompting until each is a real ``AAAA-MM``.

    A reversed range is a typo, not a request for an empty run: the second answer is
    refused and asked again, with the reason.
    """
    desde = _ask_month("Primer mes", console=console, theme=theme, lines=lines)
    while True:
        hasta = _ask_month("Último mes", console=console, theme=theme, lines=lines)
        if hasta.value >= desde.value:
            return _months(desde, hasta)
        console.print(screen.notice("el último mes es anterior al primero", theme=theme))


def _ask_month(label: str, *, console: Console, theme: Theme, lines: StreamInput) -> Period:
    """One calendar month, from a person, as the domain value object that owns the rule."""
    while True:
        answer = _ask(f"{label} (AAAA-MM)", console=console, theme=theme, lines=lines)
        try:
            return Period(answer)
        except ValueError:
            console.print(screen.notice("se espera AAAA-MM, por ejemplo 2025-01", theme=theme))


def _ask(label: str, *, console: Console, theme: Theme, lines: StreamInput) -> str:
    """Print the prompt on the owned console, read one line, and refuse end of input."""
    console.print(Text(f"{theme.prompt} {label}: ", style=theme.accent), end="")
    answer = lines.read()
    console.print()
    if answer is None:
        raise _Aborted(f"entrada terminada: falta {label.lower()}")
    return answer.strip()


def _options_month(options: DownloadOptions, flag: str) -> Period:
    """One ``--desde``/``--hasta`` value as a period; argv was already shape-checked."""
    value = options.desde if flag == "--desde" else options.hasta
    if value is None:  # the parser guarantees this cannot happen; be total anyway
        raise _Aborted(f"falta {flag}")
    return Period(value)


def _months(desde: Period, hasta: Period) -> tuple[Period, ...]:
    """Every calendar month from ``desde`` to ``hasta`` inclusive, oldest first."""
    start = datetime.strptime(desde.value, "%Y-%m")
    end = datetime.strptime(hasta.value, "%Y-%m")
    months: list[Period] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(Period(f"{year:04d}-{month:02d}"))
        year, month = (year + 1, 1) if month == _DECEMBER else (year, month + 1)
    return tuple(months)


def _password(
    data_root: Path,
    taxpayer: str,
    *,
    console: Console,
    theme: Theme,
    is_terminal: bool,
) -> str:
    """The FIEL password: the client's own ``.clave.txt`` if present, else a prompt.

    Only the line ending is stripped from the file: a FIEL password may legitimately
    begin or end with a space, and ``.strip()`` would silently hand a wrong secret to
    the key and turn "saved correctly" into "invalid password".

    The prompt uses :func:`getpass.getpass` rather than the console on purpose — Rich
    has no way to switch echo off, and a visible password is a worse defect than a
    second prompt surface. With no terminal to ask on, the run refuses instead of
    hanging on a closed stdin.
    """
    clue = _identity_folder(data_root, taxpayer) / f"{taxpayer}.clave.txt"
    if clue.is_file():
        value = clue.read_text(encoding="utf-8").rstrip("\r\n")
        if not value:
            raise _Aborted(f"la contraseña en {clue.name} está vacía")
        return value
    if not is_terminal:
        raise _Aborted(f"falta {clue.name} y no hay terminal para pedir la contraseña")
    console.print(screen.notice(f"contraseña de la FIEL para {taxpayer}", theme=theme))
    secret = getpass.getpass(f"{theme.prompt} Contraseña: ")
    if not secret:
        raise _Aborted("la contraseña no puede estar vacía")
    return secret


def _query(period: Period, direction: Direction, taxpayer: str) -> DownloadQuery:
    """One calendar month for one direction — the query the desktop screen builds.

    ``DocumentStatus.VIGENTE`` is not a preference: an XML request cannot be scoped to
    cancelled comprobantes. SAT answers ``DocumentStatus.TODOS`` with código 301 ("No se
    permite la descarga de xml que se encuentren cancelados"), because a cancelled CFDI is
    only deliverable as Metadata, never as XML. It is what ``_query_for`` sends too. The
    one deliberate difference is the direction: the screen fixes ``RECIBIDOS``, this
    binary asks for both sides of the ledger.
    """
    stamp = datetime.strptime(period.value, "%Y-%m")
    last_day = calendar.monthrange(stamp.year, stamp.month)[1]
    return DownloadQuery(
        service=ServiceType.CFDI,
        direction=direction,
        request_type=RequestType.CFDI,
        date_range=DateRange(
            datetime(stamp.year, stamp.month, 1),
            datetime(stamp.year, stamp.month, last_day, 23, 59, 59),
        ),
        rfc_solicitante=Rfc(taxpayer),
        document_status=DocumentStatus.VIGENTE,
    )


def _totals(packages: int, xmls: int, job: _Job, *, theme: Theme) -> Group:
    """What the whole run retained, and where it is — the last thing on screen."""
    source = _source_folder(job.data_root, job.taxpayer)
    return Group(
        Text("TOTAL", style=theme.title),
        Text(f"{theme.bullet} paquetes: {packages}\n{theme.bullet} xml: {xmls}"),
        Text(f"{theme.bullet} evidencia: {source}", style=theme.muted),
    )


def _report_usage(console: Console, theme: Theme, error: UsageError) -> None:
    """Explain a refused argv through the owned console, never through a traceback."""
    console.print(screen.notice(str(error), theme=theme))
    console.print(screen.notice("usa --help para ver las opciones", theme=theme))


def _setup_message(error: SetupError) -> str:
    """A ``SetupError`` as one showable line: our Spanish message plus its safe detail."""
    return f"{error} ({error.detail})" if error.detail else str(error)


def _default_data_root() -> Path:
    """The folder the executable sits in — the one an accountant drops the exe into.

    With a onefile freeze ``sys.executable`` *is* that path; an unpacked tree would put
    it beside ``_internal/`` instead, which is why the shipped build is onefile. A
    checkout falls back to the current directory so ``python -m`` stays usable.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path.cwd()


def _default_builder() -> Builder:
    """The real composition root, imported late so ``cli/`` never imports ``satcfdi``.

    Four helpers in this module import the composition root this way — the builder and the
    three questions about an installation. The reason is one sentence of §7b: ``cli/`` may
    not import the adapter, and ``composition.downloader`` imports ``satcfdi`` at module
    level. A late import keeps ``--help``, ``--version`` and a usage refusal from loading
    the adapter at all; only a run that will really talk to the SAT pays for it.
    """
    from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see docstring
        build_downloader,
    )

    return build_downloader


def _known_taxpayers(data_root: Path) -> tuple[str, ...]:
    """Which taxpayer folders exist — asked of the composition root, never walked here."""
    from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see above
        known_taxpayers,
    )

    return known_taxpayers(data_root)


def _identity_folder(data_root: Path, taxpayer: str) -> Path:
    """``<root>/<RFC>/identidad``, from the module that owns the layout."""
    from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see above
        identity_folder,
    )

    return identity_folder(data_root, taxpayer)


def _source_folder(data_root: Path, taxpayer: str) -> Path:
    """``<root>/<RFC>/source``, from the module that owns the layout."""
    from sat_descarga_masiva.composition.downloader import (  # noqa: PLC0415 - see above
        source_folder,
    )

    return source_folder(data_root, taxpayer)


@contextmanager
def _live(reporter: ProgressReporter) -> Iterator[ProgressReporter]:
    """Open the live region for the dispatch, the way the menu shell's handler does.

    The reporter is the owner of its own ``Live``; wrapping it here means the region is
    closed even when a handler returns early.
    """
    if isinstance(reporter, RichProgressReporter):
        with reporter:
            yield reporter
    else:
        yield reporter


def _pause_if_frozen() -> None:
    """Hold a double-clicked window open; a scripted run never waits for a human."""
    if not getattr(sys, "frozen", False):
        return
    if not (sys.stdin and sys.stdin.isatty()):  # a piped run has nobody to press ENTER
        return
    try:
        input("Presione ENTER para cerrar…")
    except (EOFError, KeyboardInterrupt):
        return


if __name__ == "__main__":  # `python -m sat_descarga_masiva.cli.descargar`
    raise SystemExit(run())
