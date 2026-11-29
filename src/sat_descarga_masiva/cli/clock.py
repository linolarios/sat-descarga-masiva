"""The header clock, as an injected callable — presentation chrome only (§7b).

The stamp in the header is decoration: it tells a person when the screen in front
of them was drawn, and nothing else. It is therefore **not** the engine's clock
(:class:`sat_descarga_masiva.application.ports.services.Clock`, which is a domain
collaborator this module must never reach for). Keeping the two apart is the whole
point of the seam: a presentation clock cannot influence retries, quota waits,
cursors or persisted timestamps because it is never given to anything that could.

The callable is injected rather than called globally for one reason: a test that
asserts the header of an es-MX screen must be able to say what time it is. Nothing
here reads ``TZ``, ``LANG`` or the environment.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

__all__ = ["Clock", "local_now"]

Clock = Callable[[], datetime]
"""Produces the instant the header shows. Injected; never stored as a global."""


def local_now() -> datetime:
    """The host's local time, timezone-aware — the production clock.

    Aware on purpose: an aware instant can be formatted without consulting the
    process timezone a second time, so the header and a log line cannot disagree
    about which ``29/11`` they mean.
    """
    return datetime.now().astimezone()
