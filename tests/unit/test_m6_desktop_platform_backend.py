"""M6-DESKTOP-P1: the GUI backend is chosen from the platform, never guessed.

pywebview drives a different native toolkit per platform and the two are not
interchangeable, so the choice is data (`BACKENDS`) plus a lookup — not a probe of
whatever happens to be installed. An unsupported platform raises instead of opening a
window that cannot work: a silent fall back to a headless path would hide the real
answer ("this platform is not supported yet") behind a working-looking screen.

`darwin` is deliberately absent: pywebview has a macOS backend, but this project has
never built or validated against it, and claiming support that was never verified is
the same mistake as promising a Windows capture nobody took. The platform argument is
what lets the Windows decision be tested on a Linux machine (§12).
"""

from __future__ import annotations

import inspect
import sys

import pytest

from sat_descarga_masiva.desktop import platform_backend
from sat_descarga_masiva.desktop.platform_backend import UnsupportedPlatformError, select_backend


@pytest.mark.parametrize("platform", ["linux", "linux2"])
def test_linux_gets_gtk(platform: str) -> None:
    assert select_backend(platform) == "gtk"


def test_windows_gets_edgechromium() -> None:
    assert select_backend("win32") == "edgechromium"


@pytest.mark.parametrize("platform", ["darwin", "freebsd", "aix", "emscripten", ""])
def test_an_unvalidated_platform_raises_rather_than_defaulting(platform: str) -> None:
    with pytest.raises(UnsupportedPlatformError) as caught:
        select_backend(platform)

    assert caught.value.platform == platform
    assert "validated platforms" in str(caught.value)


def test_the_default_is_this_machine() -> None:
    if sys.platform not in platform_backend.BACKENDS:  # pragma: no cover - exotic host
        with pytest.raises(UnsupportedPlatformError):
            select_backend()
    else:
        assert select_backend() == platform_backend.BACKENDS[sys.platform]


def test_the_backend_table_is_the_validated_set() -> None:
    assert platform_backend.BACKENDS == {
        "linux": "gtk",
        "linux2": "gtk",
        "win32": "edgechromium",
    }


def test_darwin_is_not_claimed() -> None:
    # Unvalidated support is not support; the failure must be explicit.
    assert "darwin" not in platform_backend.BACKENDS


def test_the_selector_takes_no_hidden_state() -> None:
    # One optional argument and a return type: the decision is a pure lookup.
    signature = inspect.signature(select_backend)

    assert list(signature.parameters) == ["platform"]
    assert signature.parameters["platform"].default is None
    assert signature.return_annotation in (str, "str")  # `from __future__` keeps it stringy
