"""M6-CLI-3E: argv becomes options, and a refusal is not an exit (§7b).

``argparse`` would print and ``SystemExit`` from inside the parser; this CLI keeps
that decision in the composition root, so the parser's whole contract is "options
or a ``UsageError``". These tests hold it to exactly that:

- the defaults are all-off, so ``sat-descarga-masiva`` with no arguments runs;
- each documented flag is recognised, alone and in company;
- anything else is refused loudly instead of being ignored;
- nothing here raises ``SystemExit`` or returns an exit code — that is not its job.
"""

from __future__ import annotations

import dataclasses

import pytest

from sat_descarga_masiva.cli.options import CliOptions, UsageError, parse_options


def test_no_arguments_means_all_defaults() -> None:
    assert parse_options([]) == CliOptions(no_animation=False, show_help=False, show_version=False)


@pytest.mark.parametrize("flag", ["--no-animation"])
def test_the_animation_flag_is_recorded(flag: str) -> None:
    assert parse_options([flag]).no_animation is True


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_the_help_flag_is_recognised(flag: str) -> None:
    options = parse_options([flag])

    assert options.show_help is True
    assert options.show_version is False


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_the_version_flag_is_recognised(flag: str) -> None:
    options = parse_options([flag])

    assert options.show_version is True
    assert options.show_help is False


def test_flags_compose() -> None:
    options = parse_options(["--no-animation", "--version"])

    assert options.no_animation is True
    assert options.show_version is True


def test_an_unknown_argument_is_refused_without_exiting() -> None:
    with pytest.raises(UsageError, match="opción desconocida: --nope"):
        parse_options(["--nope"])


def test_a_positional_argument_is_refused() -> None:
    with pytest.raises(UsageError):
        parse_options(["descargar"])


def test_options_are_immutable() -> None:
    options = parse_options([])

    with pytest.raises(dataclasses.FrozenInstanceError):
        options.no_animation = True  # type: ignore[misc]
