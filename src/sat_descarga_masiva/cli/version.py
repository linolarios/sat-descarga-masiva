"""``--version``: the installed version, with an honest fallback (§7b).

The lookup itself lives in :mod:`sat_descarga_masiva.version`, because a §6 manifest stamps
the *same* string and two copies of it would eventually disagree. What belongs to the CLI is
the presentation decision: ``--version`` prints this and exits, and ``argparse``'s own
``--version`` action is deliberately not used — it prints and exits from inside the parser,
which would take the exit decision away from the composition root and write around the
console the rest of the CLI owns.
"""

from __future__ import annotations

from sat_descarga_masiva.version import (
    DISTRIBUTION,
    FALLBACK_VERSION,
    application_version,
)

__all__ = ["DISTRIBUTION", "FALLBACK_VERSION", "cli_version"]


def cli_version(distribution: str = DISTRIBUTION) -> str:
    """The installed distribution's version, or ``"dev"`` from an uninstalled tree."""
    return application_version(distribution)
