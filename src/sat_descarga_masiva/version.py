"""The installed version — one lookup, for every surface that has to state it (§6, §7b).

It lives at the package root because the version is a fact about the **application**, not
about one of its surfaces: the CLI prints it for ``--version``, a §6 manifest stamps it onto
every stored package, and those two must never disagree. Keeping the lookup in ``cli`` made
the manifest's copy a second, hand-maintained string (``"0.1.0"``), which is exactly how a
manifest comes to record a version the build does not have.

``importlib.metadata`` answers for an installed distribution. A checkout that was never
installed has no metadata, and every surface must still start — so the fallback is ``"dev"``:
a value nobody can mistake for a release, rather than a guess or a crash.

Nothing here imports outside the standard library, so any tier may use it without pulling a
framework into a boundary.
"""

from __future__ import annotations

from importlib import metadata
from typing import Final

__all__ = ["DISTRIBUTION", "FALLBACK_VERSION", "application_version"]

DISTRIBUTION: Final = "sat-descarga-masiva"

FALLBACK_VERSION: Final = "dev"


def application_version(distribution: str = DISTRIBUTION) -> str:
    """The installed distribution's version, or ``"dev"`` from an uninstalled tree."""
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return FALLBACK_VERSION
