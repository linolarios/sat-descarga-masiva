"""The build version has one source: pyproject.toml.

A workflow that passed a fixed ``-Version`` went stale the moment the project was bumped, and the
build then died looking for a wheel that was never going to exist. These checks run on Linux, so
the drift is caught in ``make check`` and not on the next Windows run.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGING = ROOT / "packaging" / "windows"


def _declared() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def test_no_workflow_pins_a_build_version() -> None:
    pinned = [
        f"{path.name}: {line.strip()}"
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"build(-descargar)?\.ps1\s+.*-Version\b", line)
    ]

    assert pinned == [], "the version comes from pyproject.toml, not from a workflow"


def test_the_build_scripts_default_to_the_declared_version_and_refuse_a_mismatch() -> None:
    for name in ("build.ps1", "build-descargar.ps1"):
        script = (PACKAGING / name).read_text(encoding="utf-8")

        assert '[string]$Version = ""' in script, f"{name} must not hard-code a default"
        assert "pyproject.toml" in script and "tomllib" in script, f"{name} must read the project"
        assert "no coincide con pyproject.toml" in script, f"{name} must refuse a stale version"


def test_the_version_resource_matches_the_project() -> None:
    declared = _declared()
    resource = (PACKAGING / "version_info.txt").read_text(encoding="utf-8")
    numbers = (*(int(n) for n in declared.split(".")), 0)

    assert f'StringStruct("FileVersion", "{declared}")' in resource
    assert f'StringStruct("ProductVersion", "{declared}")' in resource
    assert f"filevers={numbers}" in resource
    assert f"prodvers={numbers}" in resource


def test_the_installer_default_matches_the_project() -> None:
    declared = _declared()
    script = (PACKAGING / "installer.iss").read_text(encoding="utf-8")

    assert f'#define AppVersion "{declared}"' in script
    assert f"/DAppVersion={declared}" in script
