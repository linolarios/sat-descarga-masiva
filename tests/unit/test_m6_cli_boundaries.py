"""M6-CLI-3: `rich` stays in the presentation modules, and `cli/` stays presentation.

§7b puts every animation/rendering concern in the `cli/` adapter and states that
application/domain/`contabilidad` carry no `rich` dependency. CLI-3 therefore
replaces CLI-2's absolute "nothing imports `rich`" with a *classification*: every
module under `cli/` is either **pure** (standard library plus canonical types, no
`rich`) or **presentation** (may add `rich`, still no adapters). The union must
cover the package, so a new module has to be classified before it can pass.

Six further guards keep the adapter honest as it grows:

- colour and control-sequence literals live in the theme alone;
- no module writes through the builtin ``print`` — everything goes through the
  console the composition root owns;
- no infrastructure library is imported before CLI-4 wires the real use case;
- the header clock is *not* the engine's clock, so presentation time can never
  reach a retry, a quota wait or a persisted timestamp;
- nothing under `cli/` sleeps, because the CLI never waits on behalf of the engine;
- ``__main__.py`` calls the composition root and nothing else.

The AST checker of the M3 boundary suite is reused *in shape* but copied rather
than imported: a boundary guard that can be disabled by editing its neighbour is
not a guard. A guard that silently scans nothing must fail, so a test proves the
classification covers every module and another proves the checker notices a real
import.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import sat_descarga_masiva

_SRC_ROOT = Path(sat_descarga_masiva.__file__ or "").parent
_CLI_PREFIX = "cli/"
_PACKAGE = "sat_descarga_masiva"

_PURE_CLI = (
    "cli/__init__.py",
    "cli/animation.py",
    "cli/clock.py",
    "cli/input.py",
    "cli/labels.py",
    "cli/menu.py",
    "cli/options.py",
    "cli/render.py",
    "cli/reporter.py",
    "cli/version.py",
)
"""Modules allowed `rich` nowhere: copy, decisions, argv and the static reporter."""

_PRESENTATION_CLI = (
    "cli/__main__.py",
    "cli/descargar.py",
    "cli/main.py",
    "cli/rich_reporter.py",
    "cli/screen.py",
    "cli/shell.py",
    "cli/theme.py",
)
"""Modules that may render: the only places `rich` (and colour) may appear."""

#: Packages a presentation module may name. Canonical types only: the renderer
#: consumes engine values, it never reaches for a use case, a policy or an adapter.
#: `application.setup` is included because its own contract says ``cli`` is one of its
#: two consumers: it carries the readiness *vocabulary* and the failure, no adapter.
#: ``sat_descarga_masiva.version`` is included for the same reason: it is a stdlib-only
#: lookup of the installed version, it is the *one* string ``--version`` and a §6
#: manifest both state, and keeping a second copy in ``cli`` is how a manifest came to
#: record ``"0.1.0"`` for a build that never had that version.
_CANONICAL_PREFIXES = (
    f"{_PACKAGE}.domain",
    f"{_PACKAGE}.application.ports",
    f"{_PACKAGE}.application.policies",
    f"{_PACKAGE}.application.setup",
    f"{_PACKAGE}.cli",
    f"{_PACKAGE}.version",
)

_COMPOSITION_ROOT = f"{_PACKAGE}.composition.downloader"
"""The one non-canonical module `cli/` may name: the downloader's wiring seam (§7b).

CLI-3 said "CLI-4 will hand the CLI the real Download handler". Handing it over means
the entry point names the composition root — and *only* that: `infrastructure` and
`facade` stay forbidden below, so the presentation layer asks for a wired client and
never assembles one. The import is late (inside a function) because the same module
imports `satcfdi` at import time, which is why ``--help`` does not pay for the adapter.
"""

_ENGINE_CLOCK = f"{_PACKAGE}.application.ports.services"
"""The engine's time source. The header stamp must never be it."""

_FORBIDDEN_LIBRARIES = ("satcfdi", "requests", "sqlite3", "openpyxl", "keyring")
"""Adapter dependencies: valid for CLI-4's composition, never for presentation."""

_ANSI_ESCAPE = re.compile(r"\\x1b")
_HEX_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")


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
        "application/setup.py",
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


# --- CLI-3: the classification ----------------------------------------------


def test_the_classification_covers_every_cli_module() -> None:
    classified = set(_PURE_CLI) | set(_PRESENTATION_CLI)

    assert classified == {path for path in _sources() if path.startswith(_CLI_PREFIX)}


def test_rich_is_imported_only_by_the_presentation_modules() -> None:
    imports = _imports()
    offenders = [
        (path, module)
        for path, modules in imports.items()
        if path.startswith(_CLI_PREFIX)
        for module in modules
        if _root(module) == "rich" and path not in _PRESENTATION_CLI
    ]
    assert offenders == []


def test_the_presentation_modules_actually_render_through_rich() -> None:
    # The mirror image of the previous guard: the classification is not vacuous.
    imports = _imports()

    assert all(
        any(_root(module) == "rich" for module in imports[path])
        for path in _PRESENTATION_CLI
        if path != "cli/__main__.py"
    )


def test_the_pure_modules_depend_only_on_canonical_types() -> None:
    imports = _imports()
    for path in _PURE_CLI:
        external = [
            module
            for module in imports[path]
            if not module.startswith(_CANONICAL_PREFIXES)
            and _root(module) not in sys.stdlib_module_names
        ]
        assert external == [], (path, external)


def test_every_cli_module_stays_inside_canonical_and_presentation_dependencies() -> None:
    imports = _imports()
    for path in _PRESENTATION_CLI:
        external = [
            module
            for module in imports[path]
            if not module.startswith(_CANONICAL_PREFIXES)
            and not module.startswith(_COMPOSITION_ROOT)
            and _root(module) not in sys.stdlib_module_names
            and _root(module) != "rich"
        ]
        assert external == [], (path, external)


def test_the_static_reporter_depends_on_the_port_it_implements() -> None:
    modules = _imports()["cli/reporter.py"]
    assert f"{_PACKAGE}.application.ports.progress" in modules


def test_the_rich_reporter_depends_on_the_port_it_implements() -> None:
    modules = _imports()["cli/rich_reporter.py"]
    assert f"{_PACKAGE}.application.ports.progress" in modules


def test_no_cli_module_reaches_the_adapters_yet() -> None:
    """CLI-3 composes presentation only; CLI-4 adds the real use case."""
    forbidden = (f"{_PACKAGE}.infrastructure", f"{_PACKAGE}.facade")
    offenders = [
        (path, module)
        for path, modules in _imports().items()
        if path.startswith(_CLI_PREFIX)
        for module in modules
        if module.startswith(forbidden)
    ]
    assert offenders == []


def test_the_cli_imports_no_infrastructure_libraries() -> None:
    offenders = [
        (path, module)
        for path, modules in _imports().items()
        if path.startswith(_CLI_PREFIX)
        for module in modules
        if _root(module) in _FORBIDDEN_LIBRARIES
    ]
    assert offenders == []


# --- literals, surfaces and time --------------------------------------------


def test_the_cli_never_writes_through_the_builtin_print() -> None:
    # Every line goes through the console the composition root owns, so the CLI
    # stays testable and a redirect keeps working without a global.
    offenders = [
        path
        for path, source in _sources().items()
        if path.startswith(_CLI_PREFIX)
        and any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
            for node in ast.walk(ast.parse(source, filename=path))
        )
    ]
    assert offenders == []


def test_colour_and_control_sequences_live_only_in_the_theme() -> None:
    offenders = [
        path
        for path, source in _sources().items()
        if path.startswith(_CLI_PREFIX)
        and path not in {"cli/theme.py", "cli/__init__.py"}
        and (_ANSI_ESCAPE.search(source) is not None or _HEX_COLOUR.search(source) is not None)
    ]
    assert offenders == []


def test_the_header_clock_is_not_the_engine_clock() -> None:
    """Presentation time and domain time are different collaborators (§7b)."""
    offenders = [
        path
        for path, modules in _imports().items()
        if path.startswith(_CLI_PREFIX)
        and any(module.startswith(_ENGINE_CLOCK) for module in modules)
    ]
    assert offenders == []


def test_the_cli_never_sleeps() -> None:
    offenders = [
        path
        for path, source in _sources().items()
        if path.startswith(_CLI_PREFIX)
        and any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "sleep"
            for node in ast.walk(ast.parse(source, filename=path))
        )
    ]
    assert offenders == []


def test_the_dunder_main_only_delegates() -> None:
    source = _sources()["cli/__main__.py"]
    tree = ast.parse(source, filename="cli/__main__.py")

    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    # The module builds a ``SystemExit`` around one call to the composition root,
    # and calls nothing else.
    assert [node.func.id for node in calls] == ["SystemExit", "main"]
    assert _imports()["cli/__main__.py"] == ["__future__", f"{_PACKAGE}.cli.main"]
