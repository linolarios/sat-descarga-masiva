"""``python -m sat_descarga_masiva.cli`` — delegation and nothing else (§7b).

The module's whole job is to call the composition root and hand its exit code to the
process. Keeping it this thin means the CLI can be imported, driven and tested
without a module-level side effect, while ``python -m`` still behaves like a
command line program.
"""

from __future__ import annotations

from sat_descarga_masiva.cli.main import main

if __name__ == "__main__":
    raise SystemExit(main())
