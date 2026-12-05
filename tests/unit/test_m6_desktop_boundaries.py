"""M6-DESKTOP-P1: the adapter's dependency direction, proven by scanning.

A boundary that is only described is a boundary that drifts. This module reads every
module in the package and asserts the table:

- ``desktop/`` may import the standard library and ``application.ports.desktop``, and
  may not reach ``facade``, ``infrastructure``, ``cli``, ``composition``,
  ``application.use_cases``, ``application.setup`` or the domain;
- ``desktop/bridge.py`` and ``desktop/api.py`` import no GUI or HTTP framework, which
  is what lets both transports share them;
- ``application/ports/desktop.py`` imports the standard library alone;
- only ``devserver.py`` imports ``http.server`` and only ``host.py`` imports
  ``webview``, so a transport cannot creep into the shared middle;
- ``desktop/`` never imports ``composition`` — the cycle that would make the adapter
  depend on its own launcher.

Two guards keep the guard honest: a scanner self-test proves a real import is noticed,
and a non-vacuity check proves the scan reached the modules it claims to cover. The
frontend gets the same treatment: the shipped scripts carry no clock (the P0 header
time is static text, and a live clock would be a provider concern), and the markup
loads no external image.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from sat_descarga_masiva.desktop.runtime_assets import RUNTIME_ASSETS_DIR

_PACKAGE = "sat_descarga_masiva"
_SRC = Path(__file__).resolve().parents[2] / "src" / _PACKAGE
_DESKTOP_DIR = _SRC / "desktop"
_FRONTEND = RUNTIME_ASSETS_DIR

#: What an adapter module may name, besides the standard library.
_ALLOWED_PREFIXES = (f"{_PACKAGE}.application.ports", f"{_PACKAGE}.desktop")

#: Adapters and subsystems the presentation surface must never reach.
_FORBIDDEN_PREFIXES = (
    f"{_PACKAGE}.facade",
    f"{_PACKAGE}.infrastructure",
    f"{_PACKAGE}.cli",
    f"{_PACKAGE}.composition",
    f"{_PACKAGE}.domain",
    f"{_PACKAGE}.application.use_cases",
    f"{_PACKAGE}.application.setup",
    f"{_PACKAGE}.application.policies",
)

#: Third-party libraries that only an adapter below this layer may import.
_FORBIDDEN_LIBRARIES = ("satcfdi", "requests", "keyring", "lxml", "webview", "gi", "PyQt5")

#: The shipped scripts the surface actually runs. `clock.js` is the one module allowed
#: to read the time (M6-DESKTOP-UI, B8); every other script in this list may not.
_SHIPPED_SCRIPTS = (
    "app.js",
    "bridge.js",
    "clock.js",
    "menu-actions.js",
    "render.js",
    "screens.js",
    "transport-config.js",
)

#: The one shipped module that may name the system clock.
_CLOCK_SCRIPT = "clock.js"


def _modules(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*.py"))
        if "__pycache__" not in path.parts
    }


def _package_of(relative_path: str) -> str:
    parent = Path(relative_path).parent.as_posix()
    return _PACKAGE if parent == "." else f"{_PACKAGE}.{parent.replace('/', '.')}"


def _imports(source: str, *, filename: str, prefix: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                if node.module:
                    modules.append(f"{prefix}.{node.module}")
                else:
                    modules.extend(f"{prefix}.{alias.name}" for alias in node.names)
            elif node.module is not None:
                modules.append(node.module)
        elif isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
    return modules


def _desktop_imports() -> dict[str, list[str]]:
    return {
        path: _imports(source, filename=path, prefix=_package_of(path))
        for path, source in _modules(_DESKTOP_DIR).items()
    }


def _root(module: str) -> str:
    return module.split(".", maxsplit=1)[0]


# --- the scanner, proven before it is trusted -------------------------------


def test_the_scanner_notices_a_real_import() -> None:
    modules = _imports(
        "import webview\nfrom sat_descarga_masiva.infrastructure import x\n",
        filename="<memory>",
        prefix=f"{_PACKAGE}.desktop",
    )

    assert modules == ["webview", f"{_PACKAGE}.infrastructure"]


def test_the_scanner_resolves_a_relative_import() -> None:
    modules = _imports(
        "from . import bridge\nfrom .demo import X\n",
        filename="<m>",
        prefix=f"{_PACKAGE}.desktop",
    )

    assert modules == [f"{_PACKAGE}.desktop.bridge", f"{_PACKAGE}.desktop.demo"]


def test_the_scan_reaches_the_modules_it_claims_to_guard() -> None:
    scanned = _desktop_imports()

    for expected in (
        "__init__.py",
        "api.py",
        "bridge.py",
        "contract.py",
        "demo.py",
        "devserver.py",
        "host.py",
        "menu_map.py",
        "platform_backend.py",
        "runtime_assets.py",
    ):
        assert expected in scanned, expected
    assert all(ast.parse(_modules(_DESKTOP_DIR)[path]) for path in scanned)


# --- the table --------------------------------------------------------------


def test_the_adapter_imports_only_the_stdlib_and_the_port() -> None:
    offenders = [
        (path, module)
        for path, modules in _desktop_imports().items()
        for module in modules
        if module != "__future__"
        and not module.startswith(_ALLOWED_PREFIXES)
        and _root(module) not in sys.stdlib_module_names
        # `webview` is the native transport's toolkit; its one allowed home is a test below.
        and not (module == "webview" and path == "host.py")
    ]

    assert offenders == []


def test_the_adapter_reaches_no_engine_or_shell_subsystem() -> None:
    offenders = [
        (path, module)
        for path, modules in _desktop_imports().items()
        for module in modules
        if any(module.startswith(prefix) for prefix in _FORBIDDEN_PREFIXES)
    ]

    assert offenders == []


def test_the_adapter_imports_no_adapter_library() -> None:
    offenders = [
        (path, module)
        for path, modules in _desktop_imports().items()
        for module in modules
        if _root(module) in _FORBIDDEN_LIBRARIES and module.split(".")[0] != "webview"
    ]

    assert offenders == []


def test_only_the_host_imports_webview_and_only_lazily() -> None:
    importers = [
        path
        for path, modules in _desktop_imports().items()
        if any(_root(module) == "webview" for module in modules)
    ]

    assert importers == ["host.py"]
    tree = ast.parse(_modules(_DESKTOP_DIR)["host.py"])
    module_level = [
        alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names
    ]
    assert "webview" not in module_level


def test_only_the_dev_server_imports_the_http_stack() -> None:
    offenders = [
        (path, module)
        for path, modules in _desktop_imports().items()
        for module in modules
        if _root(module) in {"http.server", "socketserver", "http"} and path != "devserver.py"
    ]

    assert offenders == []


def test_the_shared_middle_imports_no_framework() -> None:
    for path in ("bridge.py", "api.py", "contract.py", "menu_map.py"):
        modules = _desktop_imports()[path]
        assert not [
            module
            for module in modules
            if _root(module) in {"webview", "gi", "http", "socketserver", "socket", "tkinter"}
            or module.startswith("http.server")
        ], path


def test_the_desktop_package_never_imports_its_launcher() -> None:
    offenders = [
        path
        for path, modules in _desktop_imports().items()
        if any(module.startswith(f"{_PACKAGE}.composition") for module in modules)
    ]

    assert offenders == []


def test_the_application_port_imports_the_standard_library_alone() -> None:
    path = _SRC / "application" / "ports" / "desktop.py"
    modules = _imports(
        path.read_text(encoding="utf-8"),
        filename=str(path),
        prefix=f"{_PACKAGE}.application.ports",
    )

    assert [module for module in modules if _root(module) not in sys.stdlib_module_names] == []


def test_the_application_layer_never_imports_the_adapter() -> None:
    offenders = [
        path
        for path, source in _modules(_SRC / "application").items()
        for module in _imports(source, filename=path, prefix=_package_of(f"application/{path}"))
        if module.startswith(f"{_PACKAGE}.desktop")
    ]

    assert offenders == []


# --- the frontend -----------------------------------------------------------


def test_the_clock_is_the_only_shipped_script_that_reads_the_time() -> None:
    """B8: one module owns the clock; the rule is localized, not lifted."""
    for name in _SHIPPED_SCRIPTS:
        if name == _CLOCK_SCRIPT:
            continue
        source = (_FRONTEND / name).read_text(encoding="utf-8")
        for token in (
            "new Date",
            "Date.now",
            "setInterval",
            "toLocaleTimeString",
            "toLocaleDateString",
        ):
            assert token not in source, (name, token)

    clock = (_FRONTEND / _CLOCK_SCRIPT).read_text(encoding="utf-8")
    assert "new Date" in clock, "the clock module must actually read the clock"
    assert "setInterval" not in clock, "the clock re-arms with a chained setTimeout"


def test_the_markup_loads_no_external_image_or_resource() -> None:
    markup = (_FRONTEND / "index.html").read_text(encoding="utf-8")

    assert "<img" not in markup
    for token in ("http://", "https://", "//cdn"):
        assert token not in markup, token


def test_the_markup_loads_the_scripts_in_order() -> None:
    markup = (_FRONTEND / "index.html").read_text(encoding="utf-8")
    order = [
        markup.index(name)
        for name in (
            "transport-config.js",
            "clock.js",
            "bridge.js",
            "render.js",
            "screens.js",
            "menu-actions.js",
            "app.js",
        )
    ]

    assert order == sorted(order), "the transport must exist before anything asks for it"


def test_the_surface_never_reads_the_clock_from_the_page() -> None:
    # app.js is untouched from P0: its only time-like token is the resize listener.
    app_js = (_FRONTEND / "app.js").read_text(encoding="utf-8")

    assert "Date" not in app_js
    assert "setTimeout" not in app_js


def test_the_renderer_carries_no_clock_and_no_timer() -> None:
    """The state painter is a pure projection: it may not schedule anything either."""
    source = (_FRONTEND / "render.js").read_text(encoding="utf-8")

    for token in ("Date", "setTimeout", "setInterval"):
        assert token not in source, token


def test_the_renderer_names_no_bridge_and_no_command() -> None:
    """Presentation only: the painter must not know what a command or a transport is."""
    source = (_FRONTEND / "render.js").read_text(encoding="utf-8")

    for token in ("SatBridge", "activate_menu", "download_from_sat", "shutdown"):
        assert token not in source, token
