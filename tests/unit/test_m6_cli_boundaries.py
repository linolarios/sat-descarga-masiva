"""M6-CLI-1/CLI-2: `rich` stays in `cli/`, and `cli/` stays presentation.

§7b puts every animation/rendering concern in the `cli/` adapter and states that
application/domain/`contabilidad` carry no `rich` dependency. Nothing imports
`rich` today — the dependency is declared for the CLI that M6 builds — so this
guard is currently absolute: no module may import it. It is written against the
allow-listed `cli/` prefix rather than "nothing at all", so the day the adapter
lands the guard keeps meaning exactly the same thing. CLI-2 added the second
assertion in the other direction: `cli/` itself draws nothing yet, because the
static path is built first.

The M6-CLI-2 half guards what the adapter may depend on: the presentation modules
consume canonical types only (no use case, no policy, no adapter), every line goes
through an injected stream rather than a global, and nothing under `cli/` wires
infrastructure or the facade while no composition root exists.

The AST checker of the M3 boundary suite is reused *in shape* (relative imports
resolved against the module's own package) but copied rather than imported: a
boundary guard that can be disabled by editing its neighbour is not a guard.

A guard that silently scans nothing must fail, not pass, so the first test proves
the scan reached the modules it claims to protect and that the checker itself
notices a real import.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import sat_descarga_masiva

_SRC_ROOT = Path(sat_descarga_masiva.__file__ or "").parent
_CLI_PREFIX = "cli/"
_PACKAGE = "sat_descarga_masiva"


def _sources() -> dict[str, str]:
    """Every module in the package, keyed by its path relative to the package."""
    return {
        path.relative_to(_SRC_ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(_SRC_ROOT.rglob("*.py"))
    }


def _package_of(relative_path: str) -> str:
    """The package a module sits in, so a relative import resolves against it."""
    parent = Path(relative_path).parent.as_posix()
    return _PACKAGE if parent == "." else f"{_PACKAGE}.{parent.replace('/', '.')}"


def _imported_modules(source: str, *, filename: str, prefix: str) -> list[str]:
    """Every module `source` imports, named the way the boundary sees it.

    Relative imports are resolved against `prefix`, and a symbol taken from the
    root package is judged as if imported from its own module, so neither is a
    loophole.
    """
    tree = ast.parse(source, filename)
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                if node.module:
                    modules.append(f"{prefix}.{node.module}")
                else:
                    modules.extend(f"{prefix}.{alias.name}" for alias in node.names)
            elif node.module == _PACKAGE:
                modules.extend(f"{_PACKAGE}.{alias.name}" for alias in node.names)
            elif node.module is not None:
                modules.append(node.module)
        elif isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
    return modules


def _imports() -> dict[str, list[str]]:
    return {
        path: _imported_modules(source, filename=path, prefix=_package_of(path))
        for path, source in _sources().items()
    }


def _root(module: str) -> str:
    return module.split(".", maxsplit=1)[0]


def test_the_scan_reaches_the_modules_it_claims_to_guard() -> None:
    sources = _sources()
    for expected in (
        "application/ports/progress.py",
        "application/progress.py",
        "application/use_cases/execute_download.py",
        "cli/__init__.py",
        "cli/animation.py",
        "cli/labels.py",
        "cli/render.py",
        "cli/reporter.py",
        "domain/model/results.py",
    ):
        assert expected in sources, expected
    # Every discovered module parses, so nothing is skipped silently.
    assert [ast.parse(source, path) is not None for path, source in sources.items()] == [
        True
    ] * len(sources)


def test_the_checker_notices_a_real_import() -> None:
    modules = _imported_modules(
        "import rich\nfrom rich.console import Console\n",
        filename="<memory>",
        prefix="sat_descarga_masiva.application",
    )
    assert [_root(module) for module in modules] == ["rich", "rich"]


def test_rich_is_imported_only_under_the_cli_adapter() -> None:
    offenders = [
        path
        for path, modules in _imports().items()
        if any(_root(module) == "rich" for module in modules) and not path.startswith(_CLI_PREFIX)
    ]
    assert offenders == []


def test_nothing_outside_the_cli_adapter_imports_the_cli_package() -> None:
    offenders = [
        path
        for path, modules in _imports().items()
        if any(module.startswith(f"{_PACKAGE}.cli") for module in modules)
        and not path.startswith(_CLI_PREFIX)
    ]
    assert offenders == []


def test_the_progress_port_imports_only_the_standard_library() -> None:
    path = "application/ports/progress.py"
    modules = _imported_modules(_sources()[path], filename=path, prefix=_package_of(path))
    external = [module for module in modules if _root(module) not in sys.stdlib_module_names]
    assert external == []


# --- M6-CLI-2: the presentation layer, before any animation ----------------


_PURE_CLI = ("cli/labels.py", "cli/render.py")

#: Packages a presentation module may name. Canonical types only: the renderer
#: consumes engine values, it never reaches for a use case, a policy or an adapter.
_CANONICAL_PREFIXES = (
    f"{_PACKAGE}.domain",
    f"{_PACKAGE}.application.ports",
    f"{_PACKAGE}.cli",
)


def test_no_cli_module_draws_anything_yet() -> None:
    """Presentation lands before animation; CLI-3 deletes this test when it animates."""
    offenders = [
        path
        for path, modules in _imports().items()
        if path.startswith(_CLI_PREFIX) and any(_root(module) == "rich" for module in modules)
    ]
    assert offenders == []


def test_the_pure_presentation_modules_depend_only_on_canonical_types() -> None:
    imports = _imports()
    for path in _PURE_CLI:
        external = [
            module
            for module in imports[path]
            if not module.startswith(_CANONICAL_PREFIXES)
            and _root(module) not in sys.stdlib_module_names
        ]
        assert external == [], (path, external)


def test_the_static_reporter_depends_on_the_port_it_implements() -> None:
    modules = _imports()["cli/reporter.py"]
    assert f"{_PACKAGE}.application.ports.progress" in modules


def test_no_cli_module_reaches_the_adapters_yet() -> None:
    """No composition root exists, so nothing here may wire infrastructure or facade."""
    forbidden = (f"{_PACKAGE}.infrastructure", f"{_PACKAGE}.facade")
    offenders = [
        (path, module)
        for path, modules in _imports().items()
        if path.startswith(_CLI_PREFIX)
        for module in modules
        if module.startswith(forbidden)
    ]
    assert offenders == []


def test_the_cli_never_writes_through_the_builtin_print() -> None:
    # Every line goes through the injected stream, so the CLI stays testable and
    # redirection keeps working without a global.
    offenders = [
        path
        for path, source in _sources().items()
        if path.startswith(_CLI_PREFIX) and "print(" in source
    ]
    assert offenders == []
