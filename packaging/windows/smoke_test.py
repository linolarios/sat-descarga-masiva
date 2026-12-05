"""La prueba de humo del instalador: instalar, abrir, usar, cerrar, actualizar.

Corre en el runner de Windows, después de ``build.ps1``. No importa el paquete: habla con la
*aplicación instalada* como lo haría una persona, y con el mismo protocolo que usan los
navegadores de prueba (Chrome DevTools Protocol sobre el puerto de depuración que WebView2
honra en ``WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS``).

Qué prueba, en orden, y por qué cada paso importa:

1. **Instalación silenciosa** del ``.exe`` que produce Inno Setup. Si el asistente no puede
   instalar sin que nadie mire, no sirve para un contador. El ``.exe`` *instalador* se exige
   antes de ejecutarlo; la aplicación *instalada* se exige después, porque es el instalador
   quien la deja ahí: pedirla antes hace fallar la prueba en cualquier equipo, siempre.
2. **Primer arranque con datos ya elegidos**: se siembra ``configuracion.conf`` como lo haría
   una instalación anterior, con una carpeta de datos y un contribuyente. La ventana tiene que
   reportar *ese* contribuyente — el encabezado sale del mismo resolutor que las pantallas.
3. **Un flujo representativo**: la tecla ``[V]`` abre la pantalla de verificación, que corre
   siete sondas locales a través del bridge y del proveedor reales. Se comprueba que la
   pantalla se abre con contenido, y que ``Escape`` la cierra.
4. **Cierre limpio, por las dos puertas**: la primera ventana se va con la tecla **Salir**
   (``S``), que es el camino de la propia aplicación —el bridge contesta ``exit``, la página
   llama ``shutdown`` y el host destruye la ventana—; la ventana que sigue a la actualización se
   va con la **X** de la barra de título, que es ``WM_CLOSE`` dirigido al formulario de la
   aplicación (no a cualquier ventana de nivel superior del proceso: WinForms también tiene las
   suyas, y mensajear una de esas no cierra nada). El proceso debe terminar con código 0 en
   ambas.
5. **Actualización**: se vuelve a ejecutar el instalador encima y se comprueba que la
   configuración y la base de datos del contribuyente siguen intactas, y que la aplicación
   vuelve a abrir con los mismos datos.

Lo que **no** prueba, y se dice en el reporte: el selector nativo de carpetas (necesita un
clic en un diálogo del sistema) y la descarga real contra el SAT (necesita una FIEL y red).
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

import websocket  # websocket-client: herramienta de CI, no dependencia de la aplicación

APP_EXE = "SAT-Descarga-Masiva.exe"
APP_DIR_NAME = "SAT-CFDI Contabilidad"
#: The form's caption, as `desktop/host.py` sets it. The smoke test does not import the package
#: (it drives the installed application), so the title is repeated here: it is the only way to
#: tell the application's own window from the helper windows its process also owns.
WINDOW_TITLE = "SAT-CFDI CONTABILIDAD"
RFC = "AAA010101AAA"
WM_CLOSE = 0x0010


class SmokeFailure(RuntimeError):
    """A step of the smoke test did not hold. Never a silent pass."""


# --- Windows: procesos y ventanas -------------------------------------------


def _window_text(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def _window_class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def _windows_of(pid: int, *, visible_only: bool = True) -> list[int]:
    """Every top-level window owned by ``pid``, in Z-order."""
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd: int, _param: int) -> bool:
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and (not visible_only or user32.IsWindowVisible(hwnd)):
            found.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    return found


def _window_inventory(pid: int) -> str:
    """Every top-level window with its class and title, so a wrong guess names itself."""
    described = [
        f"{_window_class(hwnd)!r} title={_window_text(hwnd)!r} "
        f"visible={bool(ctypes.windll.user32.IsWindowVisible(hwnd))}"
        for hwnd in _windows_of(pid, visible_only=False)
    ]
    return "; ".join(described) or "(no top-level windows at all)"


def close_window(pid: int, timeout: float = 60.0) -> None:
    """Ask the application's own window to close, the way the title-bar X does.

    ``WM_CLOSE`` and not a kill, to the form and not to whatever came first: a WinForms process
    owns infrastructure top-level windows too (parking windows, WebView2 helpers), and a message
    posted to one of those is ignored — which is indistinguishable from "the app ignores X",
    while it is only "the test closed the wrong window".
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        for hwnd in _windows_of(pid):
            if _window_text(hwnd) == WINDOW_TITLE:
                ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                return
        time.sleep(0.5)
    raise SmokeFailure(
        f"no visible window titled {WINDOW_TITLE!r} to close; top-level windows: "
        f"{_window_inventory(pid)}"
    )


# --- Chrome DevTools Protocol ------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _target(port: int, timeout: float = 90.0) -> dict[str, Any]:
    """The page target WebView2 exposes, once it exists."""
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            with urlopen(f"http://127.0.0.1:{port}/json", timeout=5) as response:
                targets = json.load(response)
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return target
        except (URLError, OSError, ValueError) as error:
            last = error
        time.sleep(0.5)
    raise SmokeFailure(f"WebView2 never exposed a page on port {port}: {last}")


class DevTools:
    """One page, one websocket, one evaluation at a time."""

    def __init__(self, url: str) -> None:
        self._socket = websocket.create_connection(url, timeout=30)
        self._next_id = 0

    def close(self) -> None:
        self._socket.close()

    def eval(self, expression: str) -> Any:
        self._next_id += 1
        request_id = self._next_id
        self._socket.send(
            json.dumps(
                {
                    "id": request_id,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": expression,
                        "returnByValue": True,
                        "awaitPromise": True,
                    },
                }
            )
        )
        while True:
            message = json.loads(self._socket.recv())
            if message.get("id") != request_id:
                continue
            if "error" in message:
                raise SmokeFailure(f"CDP error for {expression!r}: {message['error']}")
            result = message["result"]["result"]
            if result.get("subtype") == "error":
                raise SmokeFailure(f"page error for {expression!r}: {result.get('description')}")
            return result.get("value")

    def wait_for(self, expression: str, *, timeout: float = 60.0) -> Any:
        """Poll an expression until it is truthy, and fail naming it when it never is."""
        deadline = time.time() + timeout
        value: Any = None
        while time.time() < deadline:
            value = self.eval(expression)
            if value:
                return value
            time.sleep(0.5)
        raise SmokeFailure(f"the page never reached {expression!r}; last value: {value!r}")


# --- the steps ---------------------------------------------------------------


def _read_install_log(log: Path) -> str:
    """Read Inno's log as whatever it actually is.

    Inno Setup's Unicode build writes UTF-16LE and does not always write a BOM, so reading the
    file as ``utf-16`` is a coin toss: on a BOM-less file the codec refuses the stream outright
    (``UnicodeError: UTF-16 stream does not start with BOM``), which happens *inside* the failure
    path and replaces the installer's real error with a decoding one. A log is evidence; it has
    to be readable, so the encoding is sniffed instead of assumed.
    """
    if not log.exists():
        return ""
    raw = log.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):  # UTF-16 with a BOM
        text = raw.decode("utf-16", "replace")
    elif b"\x00" in raw[:64]:  # UTF-16LE without a BOM: what Inno's Unicode build writes
        text = raw.decode("utf-16-le", "replace")
    else:
        text = raw.decode("utf-8", "replace")  # ANSI, or a UTF-8 log from another tool
    # A BOM that survived decoding is not evidence; it would print as an invisible first character.
    return text.lstrip("\ufeff")


def install(setup: Path, *, label: str) -> Path:
    """Run the setup silently. Returns the log Inno wrote, for whichever step fails next."""
    log = Path(tempfile.gettempdir()) / f"sat-install-{label}.log"
    completed = subprocess.run(
        [
            str(setup),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/NOCANCEL",
            f"/LOG={log}",
        ],
        timeout=900,
        check=False,
    )
    if completed.returncode != 0:
        raise SmokeFailure(
            f"the installer failed ({completed.returncode}); log tail:\n"
            f"{_read_install_log(log)[-3000:]}"
        )
    return log


def missing_app_report(app: Path, log: Path) -> str:
    """What the disk and the installer log say, so a misplaced install is one line to read."""
    places = [f"expected at {app}"]
    try:
        entries = sorted(entry.name for entry in app.parent.iterdir())
        places.append(f"{app.parent} holds {entries}")
    except OSError as error:
        places.append(f"{app.parent} cannot be listed: {error}")
    tail = _read_install_log(log)[-2000:] or "(the installer wrote no log)"
    return f"the installer did not place the app; {'; '.join(places)}\ninstall log tail:\n{tail}"


def seed(appdata: Path, data_root: Path) -> Path:
    """The state a previous launch would have left: a folder, a client, a download folder."""
    client = data_root / RFC
    (client / "identidad").mkdir(parents=True, exist_ok=True)
    (client / "source" / "raw").mkdir(parents=True, exist_ok=True)
    installation = appdata / "sat-descarga"
    installation.mkdir(parents=True, exist_ok=True)
    config = installation / "configuracion.conf"
    config.write_text(
        "\n".join(
            [
                f"carpeta_datos={data_root}",
                f"cliente={RFC}",
                "carpeta_descargas=descargas",
                "regimen=",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return config


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _press(devtools: DevTools, key: str) -> None:
    """Dispatch one keydown, the way the page listens for it."""
    devtools.eval(
        "document.dispatchEvent(new KeyboardEvent('keydown',{key:"
        + json.dumps(key)
        + ",bubbles:true}))"
    )


def _observe_surface(devtools: DevTools, *, expect_selected: bool) -> dict[str, Any]:
    """Read what the window says about itself, then open one screen and close it.

    Everything here goes through the same bridge and the same frontend a person uses; nothing is
    read from the package.
    """
    observed: dict[str, Any] = {}
    observed["bridge"] = devtools.wait_for(
        "document.documentElement.dataset.satBridge", timeout=120
    )
    if observed["bridge"] != "ready":
        raise SmokeFailure(f"the bridge never became ready: {observed['bridge']!r}")
    observed["taxpayer"] = devtools.eval("document.documentElement.dataset.satTaxpayer")
    observed["client"] = devtools.eval("document.querySelector('.client-value').textContent")
    observed["credential"] = devtools.eval("document.documentElement.dataset.satCredential")
    observed["status"] = devtools.eval("document.querySelector('.status-label').textContent")
    observed["title"] = devtools.eval("document.title")
    if expect_selected:
        if observed["taxpayer"] != "selected":
            raise SmokeFailure(f"no taxpayer was selected: {observed}")
        if RFC not in (observed["client"] or ""):
            raise SmokeFailure(f"the header does not name the client: {observed}")
    # One representative flow: [V] runs the seven local probes through the bridge.
    _press(devtools, "V")
    devtools.wait_for("document.querySelector('#screen').getAttribute('data-screen') === 'verify'")
    observed["panel"] = devtools.eval("document.querySelector('#screen').textContent")
    if "CREDENCIALES" not in (observed["panel"] or ""):
        raise SmokeFailure("the verification screen opened without its probes")
    _press(devtools, "Escape")
    devtools.wait_for("document.querySelector('#screen').getAttribute('aria-hidden') === 'true'")
    return observed


def run_app(
    app: Path,
    *,
    data_root: Path,
    appdata: Path,
    expect_selected: bool,
    quit_via: str = "key",
) -> dict[str, Any]:
    """Launch, prove the window works, use one screen, quit the way a person would.

    ``quit_via="key"`` presses the Salir key (``S``), which is the application's own path:
    bridge answers ``exit`` → page calls ``shutdown`` → host ``window.destroy()``.
    ``quit_via="close"`` posts ``WM_CLOSE`` to the application's window, which is what the
    title-bar **X** sends. Both must end in a clean exit, so both are exercised.
    """
    port = _free_port()
    env = dict(os.environ)
    env["APPDATA"] = str(appdata)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={port}"
    process = subprocess.Popen([str(app)], env=env, cwd=str(app.parent))
    observed: dict[str, Any] = {"quit": quit_via}
    try:
        devtools = DevTools(_target(port)["webSocketDebuggerUrl"])
        try:
            observed.update(_observe_surface(devtools, expect_selected=expect_selected))
            if quit_via == "key":
                # Quit the real way: Salir (S) → bridge `exit` → page `shutdown` →
                # host `window.destroy()`. Fire-and-forget: destroying the window drops the CDP
                # socket mid-eval, which is the success signal here, not an error.
                with contextlib.suppress(SmokeFailure):
                    _press(devtools, "S")
        finally:
            devtools.close()
        if quit_via == "close":
            # The X button, after the socket is released so a dying page cannot be evaluated.
            close_window(process.pid)
    finally:
        try:
            code = process.wait(timeout=90)
        except subprocess.TimeoutExpired:
            process.kill()
            how = "the Salir key (S)" if quit_via == "key" else "the title-bar X (WM_CLOSE)"
            raise SmokeFailure(f"the application did not exit after {how}") from None
    if code != 0:
        raise SmokeFailure(f"the application exited with {code}, not 0")
    observed["exit"] = code
    return observed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", type=Path, required=True)
    parser.add_argument("--app", type=Path, required=True)
    arguments = parser.parse_args()
    setup: Path = arguments.setup
    app: Path = arguments.app

    # Before installing, only the artefact we are about to *run* has to exist. The installed
    # application does not exist yet — the installer is what creates it — so demanding it here
    # would fail every run, on any machine, in the first two seconds.
    if not setup.exists():
        raise SmokeFailure(f"missing build output: {setup}")

    scratch = Path(tempfile.mkdtemp(prefix="sat-smoke-"))
    appdata = scratch / "appdata"
    data_root = scratch / "datos"
    data_root.mkdir(parents=True)

    print(f"instalando {setup.name} ...")
    install_log = install(setup, label="fresh")

    # After installing, the installer's own output has to be where the shortcut says. This is
    # the assertion the install is judged by: a silent setup that returns 0 and writes nothing
    # is a failed install, not a passing one.
    if not app.exists():
        raise SmokeFailure(missing_app_report(app, install_log))

    config = seed(appdata, data_root)
    before = digest(config)

    print("primer arranque, saliendo con la tecla Salir (S) ...")
    first = run_app(app, data_root=data_root, appdata=appdata, expect_selected=True)
    print(f"  encabezado: {first['client']} | FIEL: {first['credential']} | {first['status']}")

    database = data_root / "sat-descarga.sqlite3"
    if not database.is_file():
        raise SmokeFailure("the application never created its database in the data folder")

    print("actualizando encima ...")
    install(setup, label="upgrade")
    if digest(config) != before:
        raise SmokeFailure("the upgrade changed the user's configuration file")
    if not database.is_file():
        raise SmokeFailure("the upgrade removed the client database")

    print("arranque después de la actualización, cerrando con la X del título ...")
    second = run_app(
        app, data_root=data_root, appdata=appdata, expect_selected=True, quit_via="close"
    )
    if second["client"] != first["client"]:
        raise SmokeFailure("the upgrade changed which client the window reports")

    print("primer arranque sin configuración previa (estado guiado) ...")
    fresh_appdata = scratch / "appdata-vacia"
    fresh_root = scratch / "datos-vacios"
    fresh_root.mkdir(parents=True)
    empty = run_app(app, data_root=fresh_root, appdata=fresh_appdata, expect_selected=False)
    print(f"  encabezado: {empty['client']} | {empty['status']}")
    if "BIENVENIDO" not in (empty["status"] or ""):
        raise SmokeFailure(
            f"a launch with no folder chosen did not greet the user; status was {empty['status']!r}"
        )

    print(
        "OK: instalación, ventana, bridge, pantalla de verificación, salida por Salir (S), "
        "salida por la X del título, actualización y primer arranque guiado"
    )
    shutil.rmtree(scratch, ignore_errors=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SmokeFailure as failure:
        print(f"FALLO: {failure}", file=sys.stderr)
        raise SystemExit(1) from failure
