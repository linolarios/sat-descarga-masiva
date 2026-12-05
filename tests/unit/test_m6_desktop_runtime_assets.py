"""M6-DESKTOP-P1: the staged surface is exactly the runtime allowlist.

The runtime is **package data** (`sat_descarga_masiva/desktop/_assets/`) and the repo
`desktop/` is now only the design directory: `design/` (the pinned reference PNG and its
evidence), `tools/` (capture and measurement scripts) and `test/` (the browser spec
pages). Serving either directory and filtering paths would make "these are the only
files reachable" a promise a regex has to keep. Instead the runtime is an allowlist
**copied** into a staging root, and these tests prove the staged tree is exactly that
list — no extra file, no missing file, no directory.

Three of them exist to catch a future mistake rather than a current one:

- every local reference in the markup/styles resolves to an allowlisted file, so an
  asset added to the page but not to the list fails here;
- the unused `PerfectDOSVGA437.ttf` (the design source, never referenced) is not
  copied, so "the design directory ships nothing" is enforced rather than intended;
- a missing listed asset is a hard error naming it, because a partially staged
  surface opens a window with a broken font and that looks like a rendering bug.

`transport-config.js` is generated: the repo copy declares `{mode:"none"}` for the
`file://` snapshot path, and each launch rewrites it. The transport is therefore
*chosen*, never sniffed.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

from sat_descarga_masiva.desktop import runtime_assets
from sat_descarga_masiva.desktop.runtime_assets import (
    RUNTIME_ASSETS,
    RUNTIME_ASSETS_DIR,
    TRANSPORT_CONFIG_ASSET,
    RuntimeAssetError,
    TransportConfig,
    stage_runtime_assets,
)

#: The shipped runtime, as package data: the tree a wheel and a frozen build carry.
_ASSETS = RUNTIME_ASSETS_DIR

#: The repo design directory: it holds the specs, the tools and the reference PNG, and it
#: must never be what a window serves.
_DESIGN = Path(__file__).resolve().parents[2] / "desktop"


def _staged(tmp_path: Path, transport: TransportConfig) -> Path:
    return stage_runtime_assets(tmp_path / "staged", transport=transport)


def _tree(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def _transport_payload(path: Path) -> dict[str, str]:
    body = path.read_text(encoding="utf-8")
    match = re.search(r"window\.__SAT_TRANSPORT__\s*=\s*(\{.*?\});", body, re.DOTALL)
    assert match is not None, body
    return json.loads(match.group(1))


def _clock_payload(path: Path) -> dict[str, object]:
    body = path.read_text(encoding="utf-8")
    match = re.search(r"window\.__SAT_CLOCK__\s*=\s*(\{.*?\});", body, re.DOTALL)
    assert match is not None, body
    return json.loads(match.group(1))


def test_the_allowlist_is_the_agreed_manifest() -> None:
    assert RUNTIME_ASSETS == (
        "index.html",
        "styles.css",
        "app.js",
        "bridge.js",
        "clock.js",
        "render.js",
        "screens.js",
        "menu-actions.js",
        "transport-config.js",
        "assets/fonts/PerfectDOSVGA437Win.ttf",
    )


def test_every_listed_asset_exists_in_the_packaged_tree() -> None:
    missing = [name for name in RUNTIME_ASSETS if not (_ASSETS / name).is_file()]

    assert missing == []


@pytest.mark.parametrize(
    "transport",
    [
        TransportConfig.static(),
        TransportConfig.native(),
        TransportConfig.http(base="/api", token="t"),
    ],
)
def test_the_staged_tree_is_exactly_the_allowlist(
    tmp_path: Path, transport: TransportConfig
) -> None:
    staged = _staged(tmp_path, transport)

    assert _tree(staged) == set(RUNTIME_ASSETS)


@pytest.mark.parametrize("name", ["design", "tools", "test"])
def test_a_design_directory_is_never_staged(tmp_path: Path, name: str) -> None:
    assert (_DESIGN / name).is_dir(), f"{name}/ is part of the design directory"
    staged = _staged(tmp_path, TransportConfig.native())

    assert not (staged / name).exists()


def test_the_unreferenced_font_is_not_copied(tmp_path: Path) -> None:
    # The design source font appears in no @font-face, so the runtime does not ship it.
    assert (_DESIGN / "assets/fonts/PerfectDOSVGA437.ttf").is_file()

    staged = _staged(tmp_path, TransportConfig.native())

    assert not (staged / "assets/fonts/PerfectDOSVGA437.ttf").exists()


def test_every_local_reference_resolves_inside_the_staged_tree(tmp_path: Path) -> None:
    """A future asset added to the page but not to the allowlist fails here."""
    staged = _staged(tmp_path, TransportConfig.native())
    references = set(
        re.findall(r'(?:src|href)="([^"]+)"', (staged / "index.html").read_text("utf-8"))
    )
    references |= set(re.findall(r'url\("([^"]+)"\)', (staged / "styles.css").read_text("utf-8")))
    local = {
        reference
        for reference in references
        if "://" not in reference and not reference.startswith("#")
    }

    assert local  # the scan must not be vacuous
    for reference in local:
        assert (staged / reference).is_file(), reference
        assert reference in RUNTIME_ASSETS, reference


def test_the_source_transport_config_is_the_static_default() -> None:
    assert _transport_payload(_ASSETS / TRANSPORT_CONFIG_ASSET) == {"mode": "none"}


def test_the_native_launch_rewrites_the_transport(tmp_path: Path) -> None:
    staged = _staged(tmp_path, TransportConfig.native())

    assert _transport_payload(staged / TRANSPORT_CONFIG_ASSET) == {"mode": "pywebview"}


def test_the_dev_launch_writes_the_http_transport_with_its_token(tmp_path: Path) -> None:
    staged = _staged(tmp_path, TransportConfig.http(base="/api", token="tok-123"))

    assert _transport_payload(staged / TRANSPORT_CONFIG_ASSET) == {
        "mode": "http",
        "base": "/api",
        "token": "tok-123",
    }


def test_a_static_stage_keeps_the_none_mode(tmp_path: Path) -> None:
    staged = _staged(tmp_path, TransportConfig.static())

    assert _transport_payload(staged / TRANSPORT_CONFIG_ASSET) == {"mode": "none"}


def test_the_generated_config_is_deterministic() -> None:
    transport = TransportConfig.http(base="/api", token="tok")

    assert transport.script() == transport.script()
    assert transport.script().count("window.__SAT_TRANSPORT__") == 1


def test_a_static_snapshot_arms_no_clock(tmp_path: Path) -> None:
    """B8: the ``file://`` snapshot keeps the P0 header, so no timer may exist."""
    staged = _staged(tmp_path, TransportConfig.static())

    assert _clock_payload(staged / TRANSPORT_CONFIG_ASSET) == {"mode": "none"}


def test_a_dev_launch_freezes_the_clock_at_the_design_instant(tmp_path: Path) -> None:
    """Every browser gate photographs this launch, so its clock cannot drift."""
    staged = _staged(tmp_path, TransportConfig.http(base="/api", token="tok"))

    assert _clock_payload(staged / TRANSPORT_CONFIG_ASSET) == {
        "mode": "frozen",
        "year": 2026,
        "month": 11,
        "day": 28,
        "hour": 10,
        "minute": 24,
    }


def test_a_native_window_is_the_only_live_clock(tmp_path: Path) -> None:
    """A real window shows the real time; nothing else does."""
    assert TransportConfig.native().clock == runtime_assets.MODE_CLOCK_LIVE
    assert TransportConfig.http(base="/api", token="tok").clock == runtime_assets.MODE_CLOCK_FROZEN
    assert TransportConfig.static().clock == runtime_assets.MODE_CLOCK_NONE

    staged = _staged(tmp_path, TransportConfig.native())
    assert _clock_payload(staged / TRANSPORT_CONFIG_ASSET) == {"mode": "live"}


def test_the_design_instant_is_the_pinned_saturday() -> None:
    """2026-11-28 is a Saturday: the frozen header is the one ``candidate.png`` carries."""
    instant = runtime_assets.DESIGN_INSTANT

    assert date(instant["year"], instant["month"], instant["day"]).strftime("%a %d %b %Y") == (
        "Sat 28 Nov 2026"
    )
    assert (instant["hour"], instant["minute"]) == (10, 24)


def test_a_missing_asset_is_a_hard_error_naming_it(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "index.html").write_text("<!doctype html>", encoding="utf-8")

    with pytest.raises(RuntimeAssetError) as caught:
        stage_runtime_assets(tmp_path / "staged", transport=TransportConfig.native(), source=source)

    assert "styles.css" in caught.value.missing
    assert caught.value.missing != ()


def test_a_partial_stage_never_happens(tmp_path: Path) -> None:
    # The check runs before the first copy, so a broken source leaves nothing behind.
    source = tmp_path / "source"
    source.mkdir()
    for name in RUNTIME_ASSETS[:-1]:
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text("x", encoding="utf-8")

    with pytest.raises(RuntimeAssetError):
        stage_runtime_assets(tmp_path / "staged", transport=TransportConfig.native(), source=source)

    assert not (tmp_path / "staged").exists()


def test_the_stager_returns_the_root_it_staged_into(tmp_path: Path) -> None:
    dest = tmp_path / "nested" / "staged"

    assert stage_runtime_assets(dest, transport=TransportConfig.native()) == dest


def test_the_stager_is_the_only_copy_path() -> None:
    """Nothing else in `desktop/` may copy the runtime: one stager, one allowlist."""
    package = Path(runtime_assets.__file__ or "").parent
    offenders = [
        path.name
        for path in sorted(package.glob("*.py"))
        if path.name != Path(runtime_assets.__file__ or "").name
        and "shutil.copy" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []
