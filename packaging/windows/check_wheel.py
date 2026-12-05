"""Step 0's gate: an installed wheel carries and stages its own frontend, with no checkout.

Run it from *outside* the repository with the wheel installed in a clean virtualenv; that is
the machine a frozen build imitates. The last assertion is the one that matters: the assets
must resolve from ``site-packages``, not from a directory three levels up from the module.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from sat_descarga_masiva.desktop.runtime_assets import (
    RUNTIME_ASSETS,
    RUNTIME_ASSETS_DIR,
    TransportConfig,
    stage_runtime_assets,
)


def main() -> int:
    staged = stage_runtime_assets(
        Path(tempfile.mkdtemp(prefix="sat-wheel-proof-")) / "staged",
        transport=TransportConfig.native(),
    )
    missing = [name for name in RUNTIME_ASSETS if not (staged / name).is_file()]
    if missing:
        raise SystemExit(f"the wheel cannot stage {missing}")
    packages = ("site-packages", "dist-packages")
    if not any(marker in str(RUNTIME_ASSETS_DIR) for marker in packages):
        raise SystemExit(
            f"the frontend resolved outside an installed package: {RUNTIME_ASSETS_DIR}"
        )
    print(f"wheel frontend: {RUNTIME_ASSETS_DIR}")
    print(
        f"staged {len(RUNTIME_ASSETS)} assets, font included: "
        f"{(staged / 'assets/fonts/PerfectDOSVGA437Win.ttf').stat().st_size} bytes"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
