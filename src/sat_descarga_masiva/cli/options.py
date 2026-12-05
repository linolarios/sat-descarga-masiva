"""argv → options, as a pure translation that refuses instead of exiting (§7b).

Three properties matter more than the parsing itself:

- **No ``argparse``.** Its exit paths write to ``sys.stdout``/``sys.stderr`` and
  raise ``SystemExit`` from inside the parser, which would break §7b's single
  owned console and move the exit decision away from the composition root.
- **A refusal is an exception, not an exit.** :class:`UsageError` lets the caller
  choose the message, the console and the exit code; nothing here decides them.
- **The vocabulary is closed.** The only flags the CLI parses are the three it
  documents, so an unknown argument fails loudly instead of being ignored — which
  is what happens when a parser silently swallows what it does not understand.

``--no-animation`` is only *recorded* here. The rule that turns it into a mode
lives in :mod:`sat_descarga_masiva.cli.animation`, which is the single place that
decides, so this module cannot grow a second opinion.

The downloader's vocabulary is a *second* closed set (:func:`parse_download_options`),
kept apart from the menu shell's three flags. Two reasons, both structural:

- the menu shell must keep parsing exactly what it documents, so a new binary cannot
  widen its argv by accident;
- the download flags are all-or-nothing. A script that passes ``--rfc`` but forgets
  ``--hasta`` is a mistake, and turning that into an interactive prompt inside a
  scheduled run would hang instead of failing. So a partial set is a refusal here,
  which is the only place that can decide it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = [
    "AMBIENTES",
    "CliOptions",
    "DownloadOptions",
    "UsageError",
    "parse_download_options",
    "parse_options",
]


@dataclass(frozen=True)
class CliOptions:
    """What argv asked for — nothing inferred, nothing defaulted twice."""

    no_animation: bool = False
    show_help: bool = False
    show_version: bool = False


class UsageError(Exception):
    """An argv this CLI cannot honour. The caller reports it and exits ``2``."""


@dataclass(frozen=True)
class DownloadOptions:
    """What the downloader's argv asked for — nothing inferred, nothing prompted twice.

    ``ambiente`` is a plain word rather than a ``satcfdi`` value on purpose: ``cli/``
    may not import ``satcfdi`` at all, so the mapping to the real ``Environment``
    belongs to the composition root that is allowed to.
    """

    no_animation: bool = False
    show_help: bool = False
    show_version: bool = False
    data_root: Path | None = None
    rfc: str | None = None
    desde: str | None = None
    hasta: str | None = None
    ambiente: str = "produccion"

    @property
    def scripted(self) -> bool:
        """Whether argv named a taxpayer or a range at all — the mode switch.

        The switch is "did the caller try to script this", not "did the caller pass
        every flag", because a half-scripted run is exactly what must be refused
        instead of quietly turning into a prompt.
        """
        return self.rfc is not None or self.desde is not None or self.hasta is not None


AMBIENTES: Final[tuple[str, ...]] = ("produccion", "pruebas")
"""The two SAT environments a run may name, spelled the way the user types them."""

_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
"""``AAAA-MM`` and nothing else: no ``2024-13``, no ``2024-1``, no ``ene-2024``."""

_VALUE_FLAGS: Final[dict[str, str]] = {
    "--data-root": "data_root",
    "--rfc": "rfc",
    "--desde": "desde",
    "--hasta": "hasta",
    "--ambiente": "ambiente",
}


def parse_options(argv: Sequence[str]) -> CliOptions:
    """Translate argv into options, raising :class:`UsageError` on anything else."""
    no_animation = show_help = show_version = False
    for argument in argv:
        if argument == "--no-animation":
            no_animation = True
        elif argument in {"-h", "--help"}:
            show_help = True
        elif argument in {"-V", "--version"}:
            show_version = True
        else:
            raise UsageError(f"opción desconocida: {argument}")
    return CliOptions(no_animation=no_animation, show_help=show_help, show_version=show_version)


def parse_download_options(argv: Sequence[str]) -> DownloadOptions:
    """Translate the downloader's argv, raising :class:`UsageError` on anything else.

    ``--flujo=valor`` and ``--flujo valor`` are both accepted because both are what a
    person types; nothing else is guessed at. ``--help``/``--version`` short-circuit
    the range checks, so a typo in a month cannot hide the help text.
    """
    no_animation, show_help, show_version, values = _scan(argv)
    if show_help or show_version:
        return DownloadOptions(
            no_animation=no_animation, show_help=show_help, show_version=show_version
        )
    return _validated(values, no_animation=no_animation)


def _scan(argv: Sequence[str]) -> tuple[bool, bool, bool, dict[str, str]]:
    """Walk argv once, collecting booleans and raw flag values without judging them."""
    no_animation = show_help = show_version = False
    values: dict[str, str] = {}
    index = 0
    while index < len(argv):
        argument = argv[index]
        index += 1
        if argument == "--no-animation":
            no_animation = True
            continue
        if argument in {"-h", "--help"}:
            show_help = True
            continue
        if argument in {"-V", "--version"}:
            show_version = True
            continue
        name, _, inline = argument.partition("=")
        field = _VALUE_FLAGS.get(name)
        if field is None:
            raise UsageError(f"opción desconocida: {argument}")
        if inline:
            value = inline
        elif index < len(argv):
            value = argv[index]
            index += 1
        else:
            raise UsageError(f"falta el valor de {name}")
        if not value.strip():
            raise UsageError(f"valor vacío para {name}")
        values[field] = value
    return no_animation, show_help, show_version, values


def _validated(values: dict[str, str], *, no_animation: bool) -> DownloadOptions:
    """Judge the collected values and decide the mode — the only place either happens."""
    ambiente = values.get("ambiente", "produccion")
    if ambiente not in AMBIENTES:
        raise UsageError(f"ambiente desconocido: {ambiente} (usa {' o '.join(AMBIENTES)})")
    desde = values.get("desde")
    hasta = values.get("hasta")
    rfc = values.get("rfc")
    data_root = values.get("data_root")
    for flag, month in (("--desde", desde), ("--hasta", hasta)):
        if month is not None:
            _require_month(flag, month)
    if desde is not None and hasta is not None and desde > hasta:
        raise UsageError(f"--desde ({desde}) es posterior a --hasta ({hasta})")

    scripted = rfc is not None or desde is not None or hasta is not None
    if not scripted and "ambiente" in values:
        # The interactive flow always talks to the real SAT; environment selection is
        # an operator's decision, and an operator is the one passing flags.
        raise UsageError(f"--ambiente solo aplica en modo con argumentos ({', '.join(AMBIENTES)})")
    if scripted:
        missing = [
            flag
            for flag, value in (
                ("--data-root", data_root),
                ("--rfc", rfc),
                ("--desde", desde),
                ("--hasta", hasta),
            )
            if value is None
        ]
        if missing:
            raise UsageError("modo con argumentos: falta " + ", ".join(missing))

    return DownloadOptions(
        no_animation=no_animation,
        data_root=Path(data_root) if data_root is not None else None,
        rfc=rfc,
        desde=desde,
        hasta=hasta,
        ambiente=ambiente,
    )


def _require_month(flag: str, value: str) -> None:
    """Accept ``AAAA-MM`` only, so an unnoticed ``2024-1`` cannot mean January."""
    if not _MONTH.match(value.strip()):
        raise UsageError(f"{flag}: se espera AAAA-MM, llegó {value!r}")
