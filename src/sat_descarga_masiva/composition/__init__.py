"""Composition roots: the only modules that construct adapters and launch surfaces.

Each root wires one surface (the CLI, the desktop window) to the same ports. Nothing
below this package imports it.
"""

from __future__ import annotations

__all__: tuple[str, ...] = ()
