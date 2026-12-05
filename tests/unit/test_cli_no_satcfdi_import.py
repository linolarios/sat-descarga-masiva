"""`cli/` must not import ``satcfdi`` — the mapping lives in the composition root (§7b).

This is a structural gate, not a preference. ``cli/`` may not reach for the adapter, so
the SAT environment a word in argv selects is turned into a ``satcfdi`` value by
``composition/downloader.py`` — the one module in the downloader's path that is allowed
to. A import creeping back into a screen or the downloader would put the adapter inside
the presentation layer and make the CLI untestable without the real library.

The check walks the AST rather than grepping, so a string in a docstring (this module
quotes the word repeatedly) cannot make it fail, and every import form is covered.
"""

from __future__ import annotations

import ast
from pathlib import Path

CLI_DIR = Path(__file__).resolve().parents[2] / "src" / "sat_descarga_masiva" / "cli"


def _imports_of(tree: ast.AST) -> set[str]:
    """Every module an AST imports, by name; relative imports are not adapter imports."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module)
    return names


def _top_level_imports(path: Path) -> set[str]:
    """The imports of one file on disk."""
    return _imports_of(ast.parse(path.read_text(encoding="utf-8")))


def _satcfdi_imports(names: set[str]) -> list[str]:
    """The subset that reaches the adapter — the base module and anything under it."""
    return sorted(name for name in names if name == "satcfdi" or name.startswith("satcfdi."))


def test_no_module_under_cli_imports_satcfdi() -> None:
    offenders = {
        path.name: found
        for path in CLI_DIR.glob("*.py")
        if (found := _satcfdi_imports(_top_level_imports(path)))
    }
    assert offenders == {}, f"cli/ importa satcfdi: {offenders}"


def test_the_detector_refuses_both_import_forms() -> None:
    """Proven on a source string that does import satcfdi, so the gate is not a tautology."""
    tree = ast.parse("import satcfdi\nfrom satcfdi.pacs.sat import Environment\n")

    assert _satcfdi_imports(_imports_of(tree)) == ["satcfdi", "satcfdi.pacs.sat"]
