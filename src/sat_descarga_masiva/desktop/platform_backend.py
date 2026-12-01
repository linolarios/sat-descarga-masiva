"""Which GUI backend this platform gets, decided in one place.

pywebview drives a different native toolkit per platform, and the choice is not a
runtime preference: WebView2 is the Windows surface, GTK/WebKit the Linux one, and
the two are not interchangeable. Deciding here — from ``sys.platform``, never from
a probe of what happens to be installed — means an unsupported platform fails loudly
and early instead of starting a window that cannot work.

``darwin`` is deliberately *not* guessed at: pywebview's macOS backend exists, but
this project has never built or validated against it, and M6-DESKTOP-P1's scope
excludes macOS validation. Claiming support we have not verified would be the same
mistake as promising a Windows capture we cannot take.

The platform argument exists so the decision is testable for Windows on a Linux
machine: the mapping is data, and the tests are the proof (§12).
"""

from __future__ import annotations

import sys

__all__ = ["BACKENDS", "UnsupportedPlatformError", "select_backend"]

#: The backends this project has actually committed to validating.
BACKENDS: dict[str, str] = {
    "linux": "gtk",
    "linux2": "gtk",  # Python 2-era value, still reported by some interpreters
    "win32": "edgechromium",
}


class UnsupportedPlatformError(RuntimeError):
    """No validated GUI backend for this platform.

    Raised rather than defaulted: a window that opens with the wrong toolkit, or a
    silent fall back to a headless path, would hide the real answer ("this platform
    is not supported yet") behind a working-looking screen.
    """

    def __init__(self, platform: str) -> None:
        supported = ", ".join(sorted(BACKENDS))
        super().__init__(
            f"no desktop backend for platform {platform!r}: validated platforms are {supported}"
        )
        self.platform = platform


def select_backend(platform: str | None = None) -> str:
    """The pywebview ``gui=`` argument for ``platform`` (default: this machine)."""
    name = sys.platform if platform is None else platform
    backend = BACKENDS.get(name)
    if backend is None:
        raise UnsupportedPlatformError(name)
    return backend
