"""M6-DESKTOP-P1 Step 0: the runtime is package data, not a path beside the checkout.

A frozen or installed build has no repository to walk to, so the page has to arrive the way
``composition.demo_assets`` already arrives: through ``importlib.resources``. These tests are
the proof that the allowlist resolves that way and that staging from it needs nothing but the
package — the launch that used to die with ``RuntimeAssetError`` in a clean virtualenv is the
failure they exist to prevent.

One of them is a *comparison*: resolving the package through ``importlib.resources`` and
naming its directory directly must stage the same bytes. That is what keeps the resource
path from quietly becoming a second source of truth.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sat_descarga_masiva.desktop.runtime_assets import (
    ASSET_SUBDIR,
    RUNTIME_ASSETS,
    RUNTIME_ASSETS_DIR,
    RUNTIME_PACKAGE,
    TransportConfig,
    default_source,
    stage_runtime_assets,
)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_every_listed_asset_resolves_through_importlib_resources() -> None:
    root = default_source()

    assert root.is_dir()
    assert [name for name in RUNTIME_ASSETS if not (root / name).is_file()] == []


@pytest.mark.parametrize("name", RUNTIME_ASSETS)
def test_each_packaged_asset_is_a_non_empty_file(name: str) -> None:
    assert (default_source() / name).read_bytes()


def test_the_assets_live_inside_the_desktop_package() -> None:
    """The wheel ships them because they are *in* the package, not beside it."""
    assert RUNTIME_PACKAGE == "sat_descarga_masiva.desktop"
    assert RUNTIME_ASSETS_DIR.name == ASSET_SUBDIR
    assert (RUNTIME_ASSETS_DIR / "index.html").is_file()


def test_staging_from_package_data_matches_staging_from_its_path(tmp_path: Path) -> None:
    packaged = stage_runtime_assets(tmp_path / "packaged", transport=TransportConfig.native())
    by_path = stage_runtime_assets(
        tmp_path / "by-path",
        transport=TransportConfig.native(),
        source=RUNTIME_ASSETS_DIR,
    )

    assert _tree(packaged) == _tree(by_path)
