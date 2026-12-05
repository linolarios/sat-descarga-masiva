"""The frozen entry point's startup log: the evidence a windowed crash leaves behind.

``packaging/windows/entry.py`` is a PyInstaller *script*, not a module of the package, so this
test loads it by path. Three failures would be worse than no diagnostics at all, and all three
are asserted here: a probe that raises and hides the original error, a second timestamp splitting
the facts and the traceback into two files, and a clean exit recorded as a crash.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

#: The script the freeze actually runs — the same file `build.ps1` hands to PyInstaller.
ENTRY_SCRIPT = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "entry.py"


def _entry() -> ModuleType:
    """The frozen entry point, loaded from its path (it belongs to no importable package)."""
    spec = importlib.util.spec_from_file_location("sat_windows_entry", ENTRY_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _logs(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "sat-descarga" / "logs").glob("startup-*.log"))


def test_a_probe_that_raises_becomes_a_line_not_the_failure(tmp_path: Path) -> None:
    entry = _entry()

    def broken() -> str:
        raise ImportError("cannot import name 'clr'")

    assert entry._probe(lambda: "assets: present") == ["assets: present"]
    lines = entry._probe(broken)
    assert len(lines) == 1
    assert "broken" in lines[0]
    assert "cannot import name 'clr'" in lines[0]


def test_the_log_lives_under_appdata_and_computing_it_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    entry = _entry()

    path = entry._log_path()

    assert path.parent == tmp_path / "sat-descarga" / "logs"
    assert path.name.startswith("startup-")
    assert path.name.endswith("Z.log")
    assert not path.exists()


def test_a_crash_writes_facts_and_traceback_to_one_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    entry = _entry()

    def boom() -> int:
        raise RuntimeError("no WebView2 assembly")

    monkeypatch.setattr("sat_descarga_masiva.composition.desktop.main", boom)

    with pytest.raises(RuntimeError, match="no WebView2 assembly"):
        entry._run()

    logs = _logs(tmp_path)
    assert len(logs) == 1  # one timestamp, therefore one file, therefore one run
    text = logs[0].read_text(encoding="utf-8")
    assert "frozen:" in text
    assert "runtime assets:" in text
    assert "UNHANDLED EXCEPTION" in text
    assert "RuntimeError: no WebView2 assembly" in text


def test_a_clean_exit_is_not_logged_as_a_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    entry = _entry()
    monkeypatch.setattr("sat_descarga_masiva.composition.desktop.main", lambda: 0)

    with pytest.raises(SystemExit) as raised:
        entry._run()

    assert raised.value.code == 0
    logs = _logs(tmp_path)
    assert len(logs) == 1
    text = logs[0].read_text(encoding="utf-8")
    assert "UNHANDLED EXCEPTION" not in text
    assert "runtime assets:" in text


def test_the_facts_check_the_asset_dir_and_not_the_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from sat_descarga_masiva.desktop.runtime_assets import RUNTIME_ASSETS

    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.chdir(tmp_path)  # the names are relative to `_assets/`, never to the CWD
    entry = _entry()

    text = "\n".join(entry._facts())

    for name in RUNTIME_ASSETS:
        assert f"{name}=present" in text
    assert "default source:" in text
    assert "MISSING" not in text
