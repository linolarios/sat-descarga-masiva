"""Screen name → what that screen may be asked: the one closed vocabulary.

``desktop/index.html`` owns the labels, the order and the ``data-key`` letters;
``desktop/menu_map.py`` owns what a letter *means*; this module owns what a **screen**
may be asked. The wire carries three strings — ``screen``, ``action``, and a small
``params`` object — and the bridge refuses anything this module does not recognise
before a provider is ever called.

Keeping it here rather than inside ``bridge.py`` matters for the same reason
``menu_map.py`` exists: the security decision is a short, unit-testable table, and the
bridge stays dispatch. It also keeps the adapter's *vocabulary* out of the transport,
so a new screen is added in one place rather than in a growing ``if``-chain.

Two closed tables:

- ``SCREENS`` — the five screens, in wire form.
- ``SCREEN_ACTIONS`` — the actions each screen ships. History has none: its detail
  view is a *query* (with a record id), not an action, because opening a record does
  not ask the application to do anything.

The parsers below turn wire values into the port's own types and raise a
``ValueError`` subclass for everything else. ``screen_map`` is therefore the only
module that knows a wire value is a string, which is what keeps ``bridge.py`` free of
type-coercion trivia.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from sat_descarga_masiva.application.ports.desktop_screens import (
    MAX_YEAR,
    MIN_YEAR,
    MONTHS_PER_YEAR,
    Period,
    ScreenAction,
    ScreenName,
)

__all__ = [
    "MAX_FIELDS",
    "MAX_FIELD_LENGTH",
    "MAX_RECORD_LENGTH",
    "SCREENS",
    "SCREEN_ACTIONS",
    "InvalidScreenParamsError",
    "UnknownScreenActionError",
    "UnknownScreenError",
    "action_of",
    "period_of",
    "record_of",
    "screen_of",
    "values_of",
]

#: The five screens, in the order the menu presents them.
SCREENS: Final[tuple[str, ...]] = tuple(screen.value for screen in ScreenName)

#: What each screen may be asked to do. A screen absent here is still readable and
#: still opens — only its *actions* are refused.
SCREEN_ACTIONS: Final[Mapping[str, tuple[str, ...]]] = {
    ScreenName.DOWNLOAD.value: (ScreenAction.RUN.value,),
    ScreenName.PROCESS.value: (ScreenAction.RUN.value,),
    ScreenName.HISTORY.value: (),
    ScreenName.VERIFY.value: (ScreenAction.RUN.value,),
    # ``CHOOSE`` is the folder picker and ``PICK`` the file picker: the configuration screen
    # asks the *window* for a path, which is the one thing a WebView cannot supply as a value
    # (it would have to type a host path, which B5 forbids). ``INSTALL`` is the credentials
    # section's own write, separate from ``SAVE`` so a settings save can never install a FIEL
    # and an installation can never rewrite the configuration.
    ScreenName.CONFIGURE.value: (
        ScreenAction.SAVE.value,
        ScreenAction.CHOOSE.value,
        ScreenAction.PICK.value,
        ScreenAction.INSTALL.value,
    ),
}

#: A submitted configuration is bounded: the transport already caps the body, and a
#: form with ten thousand fields is not a form.
MAX_FIELDS: Final[int] = 16
MAX_FIELD_LENGTH: Final[int] = 200
MAX_RECORD_LENGTH: Final[int] = 64


class UnknownScreenError(ValueError):
    """The caller named a screen this build does not ship."""

    def __init__(self, screen: object) -> None:
        super().__init__(f"unknown screen {screen!r}: this surface ships {list(SCREENS)}")
        self.screen = screen


class UnknownScreenActionError(ValueError):
    """The named screen ships no such action."""

    def __init__(self, screen: str, action: object) -> None:
        super().__init__(
            f"screen {screen!r} does not ship action {action!r}: "
            f"it ships {list(SCREEN_ACTIONS.get(screen, ()))}"
        )
        self.screen = screen
        self.action = action


class InvalidScreenParamsError(ValueError):
    """A parameter is missing, mistyped, or outside what a screen accepts."""


def screen_of(value: object) -> ScreenName:
    """The screen a wire value names, or ``UnknownScreenError``."""
    if isinstance(value, str) and value in SCREENS:
        return ScreenName(value)
    raise UnknownScreenError(value)


def action_of(screen: ScreenName, value: object) -> ScreenAction:
    """The action this screen ships under that wire value, or ``UnknownScreenActionError``."""
    shipped = SCREEN_ACTIONS[screen.value]
    if isinstance(value, str) and value in shipped:
        return ScreenAction(value)
    raise UnknownScreenActionError(screen.value, value)


def period_of(value: object) -> Period | None:
    """A ``{year, month}`` object as a ``Period``; absent stays absent."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise InvalidScreenParamsError("period must be an object")
    year = value.get("year")
    month = value.get("month")
    # `bool` is an `int` in Python, and `True` as a year is a caller bug, not data.
    if not isinstance(year, int) or isinstance(year, bool):
        raise InvalidScreenParamsError("period.year must be an integer")
    if not isinstance(month, int) or isinstance(month, bool):
        raise InvalidScreenParamsError("period.month must be an integer")
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise InvalidScreenParamsError("period.year is outside the accepted range")
    if not 1 <= month <= MONTHS_PER_YEAR:
        raise InvalidScreenParamsError("period.month is not a month")
    return Period(year=year, month=month)


def record_of(value: object) -> str | None:
    """A history record id; absent stays absent."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise InvalidScreenParamsError("record must be a non-empty string")
    if len(value) > MAX_RECORD_LENGTH:
        raise InvalidScreenParamsError("record is longer than a record id can be")
    return value.strip()


def values_of(value: object) -> Mapping[str, str] | None:
    """A submitted configuration as ``{field: text}``; absent stays absent."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise InvalidScreenParamsError("values must be an object")
    if len(value) > MAX_FIELDS:
        raise InvalidScreenParamsError("values carries more fields than a form can")
    parsed: dict[str, str] = {}
    for field, text in value.items():
        if not isinstance(field, str) or not field.strip():
            raise InvalidScreenParamsError("every field name must be a string")
        if not isinstance(text, str):
            raise InvalidScreenParamsError(f"field {field!r} must be submitted as text")
        if len(text) > MAX_FIELD_LENGTH:
            raise InvalidScreenParamsError(f"field {field!r} is longer than a value can be")
        parsed[field] = text
    return parsed
