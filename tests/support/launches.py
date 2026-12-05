"""Where a desktop launch's owned workspace lands, as the tests must see it (§6a, hermeticity).

A launch that owns its source workspace creates it with ``mkdtemp`` under
``SAT_DESCARGA_LAUNCH_DIR`` when that is set, and under the system temp directory otherwise. The
suite sets it per test, so a launch built by one test physically cannot be seen by another: a
global ``/tmp`` scan is non-hermetic by construction — one test's leftovers fail an unrelated
test, in an order that depends on collection.

Everything the tests need to *ask* about launch directories goes through here, so the answer is
derived from the same constant the production code reads rather than a copy of its spelling.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from sat_descarga_masiva.composition.providers.desktop import WORKSPACE_ROOT_ENV

__all__ = ["launch_directories", "launch_root"]

#: The prefix every owned workspace carries (``SourceWorkspace.create``'s default).
_PREFIX = "sat-desktop-source-"


def launch_root() -> Path:
    """The base this process creates launch workspaces under (the system temp dir by default)."""
    named = os.environ.get(WORKSPACE_ROOT_ENV)
    return Path(tempfile.gettempdir()) if not named else Path(named).expanduser()


def launch_directories() -> set[Path]:
    """The launch workspaces that exist right now, under *this* process's own root."""
    root = launch_root()
    if not root.is_dir():
        return set()
    return set(root.glob(f"{_PREFIX}*"))
