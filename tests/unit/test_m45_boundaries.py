"""M4/M5: §4's boundaries, proven by scanning rather than by intention.

Two rules are load-bearing for this milestone and both are easy to erode:

- `export`/`diot` consume ledger **projections** and never reach a store, the composition
  root or a library that belongs to an adapter (§4 rule 7);
- `openpyxl` is an **infrastructure** concern (§4 rule 5), so exactly one module in `src`
  imports it, and no pure layer does.

The scanner self-tests below keep the guard honest: a scan that silently found nothing would
otherwise pass forever.
"""

from __future__ import annotations

import ast
from pathlib import Path

_PACKAGE = "sat_descarga_masiva"
_SRC = Path(__file__).resolve().parents[2] / "src" / _PACKAGE
_PURE_DIRECTORIES = ("export", "diot")
_FORBIDDEN_LIBRARIES = ("openpyxl", "sqlite3", "satcfdi", "lxml", "requests", "keyring")
_FORBIDDEN_PREFIXES = (
    f"{_PACKAGE}.infrastructure",
    f"{_PACKAGE}.composition",
    f"{_PACKAGE}.cli",
    f"{_PACKAGE}.desktop",
    f"{_PACKAGE}.application.use_cases",
)


def _modules(directory: str) -> list[Path]:
    return sorted((_SRC / directory).rglob("*.py"))


def _imported(module: Path) -> set[str]:
    """Every module name an AST imports, including ``from x import y`` bases."""
    tree = ast.parse(module.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.add(node.module)
    return names


def test_the_scan_reaches_the_modules_it_claims_to_cover() -> None:
    found = [module for directory in _PURE_DIRECTORIES for module in _modules(directory)]

    assert len(found) >= 8
    assert {module.name for module in found} >= {
        "projection.py",
        "validation.py",
        "workbook.py",
        "layout.py",
        "render.py",
        "obligation.py",
    }


def test_the_self_test_notices_a_real_import() -> None:
    names = _imported_in_source("import openpyxl\nfrom sqlite3 import connect\n")

    assert names == {"openpyxl", "sqlite3"}


def _imported_in_source(source: str) -> set[str]:
    tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.add(node.module)
    return names


def test_the_projections_import_no_adapter_and_no_library() -> None:
    for directory in _PURE_DIRECTORIES:
        for module in _modules(directory):
            imported = _imported(module)
            offending = {
                name
                for name in imported
                if name.split(".")[0] in _FORBIDDEN_LIBRARIES
                or any(
                    name == prefix or name.startswith(prefix + ".")
                    for prefix in _FORBIDDEN_PREFIXES
                )
            }
            assert not offending, f"{module}: imports {sorted(offending)}"


def test_the_workbook_value_imports_only_the_standard_library() -> None:
    imported = _imported(_SRC / "export" / "workbook.py")

    assert not {name for name in imported if name.startswith(_PACKAGE)}


def test_openpyxl_is_imported_by_one_adapter_and_nowhere_else() -> None:
    importers = [
        module
        for module in sorted(_SRC.rglob("*.py"))
        if any(name.split(".")[0] == "openpyxl" for name in _imported(module))
    ]

    assert importers == [_SRC / "infrastructure" / "export" / "xlsx_workbook.py"]


def test_the_writer_port_names_the_workbook_and_no_adapter() -> None:
    imported = _imported(_SRC / "application" / "ports" / "report_writer.py")

    assert f"{_PACKAGE}.export.workbook" in imported
    assert not {name for name in imported if name.startswith(f"{_PACKAGE}.infrastructure")}
