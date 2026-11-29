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
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

__all__ = ["CliOptions", "UsageError", "parse_options"]


@dataclass(frozen=True)
class CliOptions:
    """What argv asked for — nothing inferred, nothing defaulted twice."""

    no_animation: bool = False
    show_help: bool = False
    show_version: bool = False


class UsageError(Exception):
    """An argv this CLI cannot honour. The caller reports it and exits ``2``."""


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
