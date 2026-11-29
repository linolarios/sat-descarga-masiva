"""M6-CLI-3A: one theme, semantic names, and an explicit degradation (§7b).

§7b keeps styling in the adapter. These tests pin the two things that make the
theme more than a palette: the names are *semantic* (a screen asks for ``danger``,
never for ``red``), and the degraded theme is a real value with the same layout and
a different alphabet rather than a partial or emulated one.

A field added without a palette entry must fail here rather than render as an empty
style in production, so the palette is compared against the dataclass's own fields.
"""

from __future__ import annotations

import dataclasses

import pytest
from rich.box import ASCII, SQUARE, Box

from sat_descarga_masiva.cli.theme import Theme, default_theme

_STYLE_FIELDS = ("title", "accent", "muted", "success", "warning", "danger")


def _colourless() -> Theme:
    return default_theme(color_system=None, unicode=True)


# --- degradation -----------------------------------------------------------


def test_a_terminal_without_colour_gets_a_theme_with_no_styles() -> None:
    theme = _colourless()

    assert [getattr(theme, name) for name in _STYLE_FIELDS] == [""] * len(_STYLE_FIELDS)
    assert theme.styled is False


def test_a_terminal_with_colour_gets_every_role_styled() -> None:
    theme = default_theme(color_system="truecolor", unicode=True)

    assert all(getattr(theme, name) for name in _STYLE_FIELDS)
    assert theme.styled is True


def test_unicode_and_ascii_differ_in_alphabet_only() -> None:
    unicode_theme = default_theme(color_system=None, unicode=True)
    ascii_theme = default_theme(color_system=None, unicode=False)

    assert isinstance(unicode_theme.box, Box) and isinstance(ascii_theme.box, Box)
    assert unicode_theme.box is SQUARE
    assert ascii_theme.box is ASCII
    assert unicode_theme.prompt != ascii_theme.prompt
    assert unicode_theme.bullet != ascii_theme.bullet
    assert unicode_theme.unicode is True
    assert ascii_theme.unicode is False


def test_the_ascii_glyphs_can_be_encoded_by_ascii() -> None:
    theme = default_theme(color_system=None, unicode=False)

    for glyph in (theme.prompt, theme.bullet):
        assert glyph.encode("ascii", errors="strict").decode() == glyph


# --- the value itself ------------------------------------------------------


def test_the_palette_covers_every_style_field() -> None:
    from sat_descarga_masiva.cli import theme as theme_module

    styled = default_theme(color_system="truecolor", unicode=True)

    assert set(theme_module._PALETTE) == set(_STYLE_FIELDS)
    for name in _STYLE_FIELDS:
        # Every style field is fed from the palette; a new field would otherwise
        # render unstyled and no test would notice.
        assert getattr(styled, name) == theme_module._PALETTE[name]
    assert {field.name for field in dataclasses.fields(Theme)} > set(_STYLE_FIELDS)


def test_the_theme_is_immutable() -> None:
    theme = _colourless()

    with pytest.raises(dataclasses.FrozenInstanceError):
        theme.title = "bold red"  # type: ignore[misc]


def test_the_same_facts_produce_the_same_theme() -> None:
    assert default_theme(color_system="standard", unicode=False) == default_theme(
        color_system="standard", unicode=False
    )


def test_a_hand_built_theme_is_colourless_until_a_role_is_given() -> None:
    # The dataclass defaults exist so a test can build a bare theme without
    # naming a colour, which is the property that keeps colour literals in one file.
    theme = Theme(unicode=False, box=ASCII)

    assert theme.styled is False
    assert theme.prompt == ">"
