"""``--version``: the installed version, with an honest fallback (§7b).

``importlib.metadata`` answers for an installed distribution. A checkout that was
never installed has no metadata, and the CLI must still start — so the fallback is
``"dev"``: a value nobody can mistake for a release, rather than a guess or a
crash.

``argparse``'s ``--version`` action is deliberately not used for this: it prints
and exits from inside the parser, which would take the exit decision away from the
composition root and write around the console the rest of the CLI owns.
"""

from __future__ import annotations

from importlib import metadata
from typing import Final

__all__ = ["DISTRIBUTION", "FALLBACK_VERSION", "cli_version"]

DISTRIBUTION: Final = "sat-descarga-masiva"
FALLBACK_VERSION: Final = "dev"


def cli_version(distribution: str = DISTRIBUTION) -> str:
    """The installed distribution's version, or ``"dev"`` from an uninstalled tree."""
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return FALLBACK_VERSION
