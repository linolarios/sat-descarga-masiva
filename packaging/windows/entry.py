"""The frozen entry point: PyInstaller needs a script, not a module path.

``sat_descarga_masiva.composition.desktop:main`` is the one launcher — the same function
``python -m sat_descarga_masiva.composition.desktop`` runs — so the frozen build does not
grow a second start-up path that could drift from the one the tests and `make desktop-smoke`
exercise. This file exists only because ``Analysis`` takes a script and a package module is
not one.
"""

from __future__ import annotations

from sat_descarga_masiva.composition.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())
