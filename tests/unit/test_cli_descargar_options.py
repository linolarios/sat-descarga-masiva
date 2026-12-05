"""The downloader's argv is a closed vocabulary, and a partial set is refused (§7b).

Nothing here imports the engine: these are the rules a script depends on, decided in one
pure translation. The two that matter most are negative — an unknown flag never gets
ignored, and a half-scripted run never turns into a prompt.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sat_descarga_masiva.cli.options import (
    AMBIENTES,
    DownloadOptions,
    UsageError,
    parse_download_options,
)

FULL_VALUES: dict[str, str] = {
    "--data-root": "/tmp/datos",
    "--rfc": "AAA010101AAA",
    "--desde": "2025-01",
    "--hasta": "2025-03",
}


def _argv(values: dict[str, str], *extra: str) -> list[str]:
    """``{flag: value}`` as the argv a person would type, plus any trailing flags."""
    argv: list[str] = []
    for flag, value in values.items():
        argv += [flag, value]
    return [*argv, *extra]


def test_no_arguments_is_the_interactive_mode() -> None:
    options = parse_download_options([])

    assert options == DownloadOptions()
    assert options.scripted is False
    assert options.ambiente == "produccion"


def test_a_full_set_is_the_scripted_mode() -> None:
    options = parse_download_options(_argv(FULL_VALUES))

    assert options.scripted is True
    assert options.data_root == Path("/tmp/datos")
    assert options.rfc == "AAA010101AAA"
    assert (options.desde, options.hasta) == ("2025-01", "2025-03")
    assert options.ambiente in AMBIENTES


def test_the_inline_form_is_the_same_request() -> None:
    options = parse_download_options([f"{flag}={value}" for flag, value in FULL_VALUES.items()])

    assert options.data_root == Path("/tmp/datos")
    assert options.scripted is True


@pytest.mark.parametrize("missing", sorted(FULL_VALUES))
def test_a_partial_set_names_what_is_missing(missing: str) -> None:
    values = {flag: value for flag, value in FULL_VALUES.items() if flag != missing}

    with pytest.raises(UsageError, match=missing):
        parse_download_options(_argv(values))


def test_an_unknown_flag_is_refused_not_ignored() -> None:
    with pytest.raises(UsageError, match="--desd"):
        parse_download_options(["--desd", "2025-01"])


def test_a_flag_without_a_value_is_refused() -> None:
    with pytest.raises(UsageError, match="--hasta"):
        parse_download_options(["--hasta"])


def test_an_empty_value_is_refused() -> None:
    with pytest.raises(UsageError, match="vacío"):
        parse_download_options(["--rfc", "   "])


@pytest.mark.parametrize("month", ["2025-13", "2025-1", "ene-2025", "2025", "25-01"])
def test_a_month_must_be_aaaa_mm(month: str) -> None:
    with pytest.raises(UsageError, match="AAAA-MM"):
        parse_download_options(["--desde", month])


def test_a_reversed_range_is_refused_not_swapped() -> None:
    values = {**FULL_VALUES, "--desde": "2025-03", "--hasta": "2025-01"}

    with pytest.raises(UsageError, match="posterior"):
        parse_download_options(_argv(values))


def test_an_unknown_environment_is_refused() -> None:
    with pytest.raises(UsageError, match="ambiente"):
        parse_download_options(_argv(FULL_VALUES, "--ambiente", "sandbox"))


def test_the_test_environment_is_only_reachable_with_flags() -> None:
    """A double-click cannot spend a run against the test service (§7)."""
    options = parse_download_options(_argv(FULL_VALUES, "--ambiente", "pruebas"))

    assert options.ambiente == "pruebas"
    with pytest.raises(UsageError, match="--ambiente"):
        parse_download_options(["--ambiente", "pruebas"])


def test_a_data_root_alone_stays_interactive() -> None:
    options = parse_download_options(["--data-root", "/tmp/datos"])

    assert options.scripted is False
    assert options.data_root == Path("/tmp/datos")


def test_help_wins_over_a_malformed_range() -> None:
    options = parse_download_options(["--desde", "2025-13", "--help"])

    assert options.show_help is True
    assert options.scripted is False


def test_version_is_recorded() -> None:
    assert parse_download_options(["--version"]).show_version is True
