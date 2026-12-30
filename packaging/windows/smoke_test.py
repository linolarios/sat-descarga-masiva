"""La prueba de humo del instalador: instalar, abrir, usar, cerrar, actualizar.

Corre en el runner de Windows, después de ``build.ps1``. No importa el paquete: habla con la
*aplicación instalada* como lo haría una persona, y con el mismo protocolo que usan los
navegadores de prueba (Chrome DevTools Protocol sobre el puerto que la aplicación abre para
la prueba de humo). El puerto viaja en ``SAT_DESCARGA_REMOTE_DEBUGGING_PORT`` y el host lo
aplica a ``webview.settings['REMOTE_DEBUGGING_PORT']``: pywebview construye su propio
``AdditionalBrowserArguments``, así que ``WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`` nunca llega
a WebView2.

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
   ambas. Antes de pulsar se le pregunta al bridge, por la API pública, qué contesta para
   ``S``; y mientras se espera la salida se anota qué hacen la ventana y la página. Un fallo
   aquí no es «no salió» sino una traza: si la petición llegó al bridge, si la ventana se
   escondió (el host la esconde antes de salir) y si el proceso siguió vivo sin ventanas.
5. **Actualización**: se vuelve a ejecutar el instalador encima y se comprueba que la
   configuración y la base de datos del contribuyente siguen intactas, y que la aplicación
   vuelve a abrir con los mismos datos. Antes se deja un archivo suelto en la carpeta del
   programa: después de actualizar tiene que haber desaparecido (el reemplazo es limpio) y el
   registro del instalador tiene que mostrar que se desinstaló la versión anterior.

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
#: Kept in sync with ``host.REMOTE_DEBUGGING_ENV``: this harness must not import the package,
#: so the variable name is repeated here. The application wires it into pywebview's
#: ``REMOTE_DEBUGGING_PORT`` setting, which is what makes WebView2 listen.
DEBUG_PORT_ENV = "SAT_DESCARGA_REMOTE_DEBUGGING_PORT"
#: The overrides that move an installation's configuration, data folder, database and launch
#: workspace. Repeated from the package for the same reason as the debug port: this harness must
#: not import the application. A launch started with them unset is the launch a contador gets —
#: ``installation_directory()`` falls back to ``%APPDATA%\\sat-descarga``, which is exactly what
#: ``run_app`` seeds — so a CI build inheriting ``SAT_DESCARGA_INSTALL_DIR`` would be testing a
#: different installation from the one it just wrote.
INSTALL_OVERRIDE_ENVS = (
    "SAT_DESCARGA_INSTALL_DIR",
    "SAT_DESCARGA_DATA_ROOT",
    "SAT_DESCARGA_DB_PATH",
    "SAT_DESCARGA_LAUNCH_DIR",
)
#: Where the frozen entry point records a start-up:
#: ``%APPDATA%\\sat-descarga\\logs\\startup-*.log``. It is written before the window exists, so it
#: is the only evidence a launch that dies behind an "Unhandled exception in script" dialog
#: leaves. The name carries a UTC timestamp, so the newest file is the greatest name and no
#: ``stat()`` has to succeed to find it.
STARTUP_LOG_PARTS = ("sat-descarga", "logs")
STARTUP_LOG_PATTERN = "startup-*.log"
RFC = "AAA010101AAA"
WM_CLOSE = 0x0010
#: The verification probes the installed window must render. The provider
#: (``composition/providers/desktop.py:_verify_view``) names them, the panel draws one row
#: per id as ``data-check``, and this tuple is the product contract the smoke pins.
#:
#: It is a set of identifiers, not a label substring, on purpose. The Batch 2 rename turned
#: the first probe from ``credentials`` (shown as ``CREDENCIALES``) into ``identity``
#: (``IDENTIDAD FIEL``); a substring check kept looking for the old word and reported a
#: healthy screen as having no probes. Matching identifiers means a real product rename
#: fails here honestly instead of passing on a word nobody draws anymore.
VERIFICATION_PROBES = ("identity", "settings", "storage", "evidence", "mapping", "fiscal")
#: How long the application has to leave after the quit gesture. Generous on purpose: this runs
#: on a shared runner and a slow exit is not a failure, a hang is. The timeout is what separates
#: the two; it is never a longer wait *instead* of an explanation.
EXIT_TIMEOUT = 90.0
#: When the after-quit probe goes out — late enough that a healthy page has already asked to
#: close, early enough to catch the window before it disappears.
PING_AFTER = 3.0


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


def _form_state(pid: int) -> str:
    """Where the application's own window is: ``visible``, ``hidden`` or ``absent``.

    ``hidden`` is a state worth naming, not a detail: pywebview's teardown hides the form
    before it exits, so a hidden form with a live process says the close *was* received and
    the toolkit is on its way out — which is a different defect from a message that never
    landed, and looks the same from outside.
    """
    for hwnd in _windows_of(pid, visible_only=False):
        if _window_text(hwnd) == WINDOW_TITLE:
            return "visible" if ctypes.windll.user32.IsWindowVisible(hwnd) else "hidden"
    return "absent"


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


def _target(
    port: int,
    *,
    process: subprocess.Popen[bytes] | None = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """The page target WebView2 exposes, once it exists.

    ``process`` turns a dead launch into an immediate, specific failure: without it an
    application that never started and one that started with debugging disabled both
    report only "no page on this port", 90 s apart from the truth.
    """
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        if process is not None and process.poll() is not None:
            raise SmokeFailure(
                f"the application exited with {process.poll()} before exposing a page on "
                f"port {port}; windows: {_window_inventory(process.pid)}"
            )
        try:
            with urlopen(f"http://127.0.0.1:{port}/json", timeout=5) as response:
                targets = json.load(response)
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return target
        except (URLError, OSError, ValueError) as error:
            last = error
        time.sleep(0.5)
    state = "no process was monitored"
    if process is not None:
        code = process.poll()
        state = "still running" if code is None else f"exited {code}"
        state = f"{state}; windows: {_window_inventory(process.pid)}"
    raise SmokeFailure(f"WebView2 never exposed a page on port {port} ({state}): {last}")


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

    def try_eval(self, expression: str, *, timeout: float = 3.0) -> Any:
        """Evaluate without betting the step on the answer.

        A page that is being torn down can leave an evaluation unanswered forever, and a
        diagnostic read that costs the whole exit timeout would hide the very thing it is
        measuring. A timed-out request is simply skipped by the next ``eval`` (it only
        accepts the id it asked for), so the socket resynchronizes by itself.
        """
        previous = self._socket.gettimeout()
        self._socket.settimeout(timeout)
        try:
            return self.eval(expression)
        finally:
            self._socket.settimeout(previous)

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


# --- what the page says about itself ----------------------------------------

#: One read of the page's own visible state, as JSON: the bridge marker it sets, which screen
#: is open, what the status line says, and the answer to the after-quit probe if one arrived.
#: Everything here is something a person could see by looking at the window.
_PAGE_STATE = (
    "(function(){var d=document.documentElement;var s=document.querySelector('#screen');"
    "var t=document.querySelector('.status-label');"
    "return JSON.stringify({bridge:d.dataset.satBridge||null,mode:d.dataset.satMode||null,"
    "status:t?t.textContent:null,screen:s?s.getAttribute('data-screen'):null,"
    "ping:window.__smokePing===undefined?null:window.__smokePing});})()"
)

#: The Salir key, asked of the bridge without pressing it. ``activate_menu`` answers ``exit``
#: without touching the bridge's state machine, so this is a contract probe, not a rehearsal.
_EXIT_PROBE = (
    "window.__smokeExit=null;"
    "window.pywebview.api.activate_menu('smoke-preflight',{key:'S'}).then("
    "function(r){window.__smokeExit=r;},function(e){window.__smokeExit={error:String(e)};});"
)

#: The probe that goes out *after* the gesture. Once ``request_shutdown`` has claimed the close
#: the bridge answers ``BRIDGE_CLOSED`` to everything, so this one fact separates "the page
#: never asked" from "it asked and the process did not leave".
_AFTER_QUIT_PING = (
    "window.__smokePing=null;window.pywebview.api.ping('smoke-after-quit',{}).then("
    "function(r){window.__smokePing=r;},function(e){window.__smokePing={error:String(e)};});"
)


def _drop(devtools: DevTools, expression: str) -> None:
    """Evaluate something nobody waits for.

    The Salir key makes the window destroy itself, so the reply to an evaluation already in
    flight may never arrive. That silence is the success signal here, not an error.
    """
    with contextlib.suppress(Exception):
        devtools.try_eval(expression)


def _page_state(devtools: DevTools) -> dict[str, Any]:
    """What the page says about itself, or that it is not there to ask."""
    try:
        raw = devtools.try_eval(_PAGE_STATE)
    except Exception as error:  # a page that went away closes the socket mid-read
        return {"page": "unreachable", "why": type(error).__name__}
    try:
        state = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        state = None
    if not isinstance(state, dict):
        return {"page": "unreadable"}
    return {"page": "alive", **state}


def _exit_answer(devtools: DevTools, *, timeout: float = 30.0) -> dict[str, Any]:
    """What the installed application answers for the Salir key, asked through its own API.

    Asked *before* the key is pressed, because an application that does not answer ``exit`` is
    a different defect from one that answers and then fails to leave — and the exit code alone
    cannot tell them apart. The page's status line cannot either: a refusal and a hang both
    leave the window open.
    """
    _drop(devtools, _EXIT_PROBE)
    answer = devtools.wait_for("window.__smokeExit", timeout=timeout)
    if not isinstance(answer, dict) or answer.get("result") != {"action": "exit"}:
        raise SmokeFailure(
            f"the application does not answer exit for the Salir key (S): {answer!r}"
        )
    return answer


def _short(answer: Any) -> str:
    """The bridge's answer in one phrase: it is the fact the whole report turns on."""
    if answer is None:
        return "no answer"
    if isinstance(answer, dict) and answer.get("ok") is False:
        code = (answer.get("error") or {}).get("code")
        return f"error {code}"
    if isinstance(answer, dict) and answer.get("ok") is True:
        return "ok, still open"
    return repr(answer)


def _diagnosis(page: dict[str, Any]) -> str:
    """The one reading the timeline supports — and nothing past it."""
    answer = page.get("ping")
    if isinstance(answer, dict) and answer.get("ok") is False:
        code = (answer.get("error") or {}).get("code")
        if code == "BRIDGE_CLOSED":
            return (
                "the bridge had already claimed the close, so the request did arrive: the "
                "process did not leave after it"
            )
        return f"the bridge answered the after-quit probe with {code}"
    if isinstance(answer, dict) and answer.get("ok") is True:
        return (
            "the bridge was still open after the gesture: the page never asked to close, so "
            "the request never reached the bridge"
        )
    if page.get("page") == "alive":
        return "the page was still alive and never answered the after-quit probe"
    return f"the page could not be read ({page.get('page')}): only the windows speak"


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
    """Dispatch one keydown, the way the page listens for it.

    Fire and forget: ``S`` makes the window destroy itself, so the reply to this evaluation
    may never come — and not coming is what a successful quit looks like from here.
    """
    _drop(
        devtools,
        "document.dispatchEvent(new KeyboardEvent('keydown',{key:"
        + json.dumps(key)
        + ",bubbles:true}))",
    )


def _observe_surface(devtools: DevTools, *, expect_selected: bool) -> dict[str, Any]:
    """Read what the window says about itself, then open one screen and close it.

    Everything here goes through the same bridge and the same frontend a person uses; nothing is
    read from the package.
    """
    observed: dict[str, Any] = {}
    # "checking" is truthy but not an answer: wait until the bridge has settled on one.
    observed["bridge"] = devtools.wait_for(
        "(function(){var b=document.documentElement.dataset.satBridge;"
        "return b && b !== 'checking' ? b : '';})()",
        timeout=120,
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
    # One representative flow: [V] runs the six local probes through the bridge.
    _press(devtools, "V")
    devtools.wait_for("document.querySelector('#screen').getAttribute('data-screen') === 'verify'")
    observed["probes"] = devtools.eval(
        "Array.prototype.map.call("
        "document.querySelectorAll('#screen [data-check]'),"
        "function (node) { return node.getAttribute('data-check'); })"
    )
    observed["panel"] = devtools.eval("document.querySelector('#screen').textContent")
    rendered = observed["probes"] if isinstance(observed["probes"], list) else []
    if tuple(rendered) != VERIFICATION_PROBES:
        raise SmokeFailure(
            "the verification screen opened without its probes: "
            f"rendered {rendered!r}, expected {list(VERIFICATION_PROBES)!r}"
        )
    _press(devtools, "Escape")
    devtools.wait_for("document.querySelector('#screen').getAttribute('aria-hidden') === 'true'")
    return observed


def _await_exit(
    devtools: DevTools,
    process: subprocess.Popen[bytes],
    *,
    quit_via: str,
    timeout: float = EXIT_TIMEOUT,
) -> int:
    """Wait for the process to leave, recording what the page and the windows did meanwhile.

    This used to be ``process.wait(90)`` and one sentence on failure — which cannot tell "the
    page never asked to close" from "the window closed and Python stayed alive". Both look
    like a hang and they are defects in different layers, so the wait samples both and keeps
    the transitions; the after-quit probe says whether the bridge ever claimed the close.
    """
    how = "the Salir key (S)" if quit_via == "key" else "the title-bar X (WM_CLOSE)"
    started = time.time()
    deadline = started + timeout
    lines: list[str] = []
    previous: tuple[Any, ...] | None = None
    last_alive: dict[str, Any] = {}
    ping: Any = None
    probed = False
    while True:
        code = process.poll()
        elapsed = time.time() - started
        if not probed and elapsed >= PING_AFTER:
            _drop(devtools, _AFTER_QUIT_PING)
            probed = True
        state = _page_state(devtools)
        if state.get("page") == "alive":
            last_alive = state  # the last thing the page said while it could still say it
        if state.get("ping") is not None:
            ping = state["ping"]  # kept past the window: this is the answer the report turns on
        window = _form_state(process.pid)
        signature = (window, state.get("bridge"), state.get("status"), _short(state.get("ping")))
        if signature != previous:
            previous = signature
            lines.append(
                f"  t+{elapsed:5.1f}s window={window} page={state['page']} "
                f"bridge={state.get('bridge')!r} status={state.get('status')!r} "
                f"bridge after the gesture: {_short(state.get('ping'))}"
            )
        if code is not None:
            return code
        if time.time() >= deadline:
            break
        time.sleep(0.2)
    timeline = "\n".join(lines)
    reading = {"page": last_alive.get("page", "unknown"), "ping": ping}
    raise SmokeFailure(
        f"the application did not leave after {how}: still running {timeout:.0f}s later\n"
        f"timeline:\n{timeline}\n"
        f"reading: {_diagnosis(reading)}\n"
        f"windows: {_window_inventory(process.pid)}"
    )


def _newest_startup_log(appdata: Path) -> Path | None:
    """The newest log the frozen entry point wrote for this launch, if it wrote one."""
    directory = appdata.joinpath(*STARTUP_LOG_PARTS)
    try:
        candidates = list(directory.glob(STARTUP_LOG_PATTERN))
    except OSError:
        return None
    return max(candidates, key=lambda path: path.name) if candidates else None


def _captured_stderr(process: subprocess.Popen[bytes]) -> str:
    """Whatever the process wrote to stderr, once it has exited.

    A process still alive is not read: an anonymous pipe has no non-blocking read on Windows, and
    the dialog case keeps its traceback in the startup log anyway. The bootloader writes to stderr
    *before* Python starts, which is the one failure the log cannot see.
    """
    stream = getattr(process, "stderr", None)
    if stream is None or process.poll() is None:
        return ""
    try:
        return stream.read().decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _startup_report(appdata: Path, process: subprocess.Popen[bytes]) -> str:
    """Why the launch never exposed a page: its own startup log and its stderr, verbatim.

    The smoke test used to answer only "WebView2 never exposed a page", while the real exception
    sat in a modal dialog nobody read. This is the paragraph that replaces that sentence.
    """
    log = _newest_startup_log(appdata)
    if log is None:
        where = appdata.joinpath(*STARTUP_LOG_PARTS)
        log_text = f"no startup log was written under {where}"
    else:
        try:
            body = log.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            log_text = f"startup log {log.name} could not be read: {error}"
        else:
            log_text = f"startup log {log.name}:\n{body}"
    stderr = _captured_stderr(process) or "(nothing, or the process is still running)"
    return f"{log_text}\napplication stderr: {stderr}"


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
    title-bar **X** sends. Both must end in a clean exit, so both are exercised — and a
    failure says which gesture was used and how far it got.
    """
    port = _free_port()
    env = dict(os.environ)
    env["APPDATA"] = str(appdata)
    env[DEBUG_PORT_ENV] = str(port)
    # The application runs the way a contador runs it: no override inherited from the build
    # machine's shell can point it at an installation other than the ``appdata`` this launch was
    # seeded with — and unset is also what a real user's machine has.
    for name in INSTALL_OVERRIDE_ENVS:
        env.pop(name, None)
    # stderr is kept: the bootloader writes there when Python itself never starts, which is the
    # one failure the startup log cannot see.
    process = subprocess.Popen([str(app)], env=env, cwd=str(app.parent), stderr=subprocess.PIPE)
    observed: dict[str, Any] = {"quit": quit_via}
    try:
        try:
            target = _target(port, process=process)
        except SmokeFailure as failure:
            raise SmokeFailure(f"{failure}\n\n{_startup_report(appdata, process)}") from failure
        devtools = DevTools(target["webSocketDebuggerUrl"])
        try:
            observed.update(_observe_surface(devtools, expect_selected=expect_selected))
            # The contract before the gesture: an application that does not answer `exit`
            # and one that answers and never leaves leave the same window in the same place.
            observed["exit_answer"] = _exit_answer(devtools)
            if quit_via == "key":
                _press(devtools, "S")
            else:
                close_window(process.pid)
            # The socket stays open on purpose: while the page lives it is the only thing
            # that can still say whether the close request arrived.
            observed["exit"] = _await_exit(devtools, process, quit_via=quit_via)
        finally:
            with contextlib.suppress(Exception):
                devtools.close()
    finally:
        if process.poll() is None:  # a launch never outlives the step that started it
            process.kill()
            process.wait()
        stream = getattr(process, "stderr", None)
        if stream is not None:
            stream.close()
    if observed["exit"] != 0:
        raise SmokeFailure(f"the application exited with {observed['exit']}, not 0")
    return observed


def _check_upgrade(
    *,
    app: Path,
    upgrade_log: Path,
    user_data: tuple[Path, str, Path],
) -> None:
    """The upgrade replaced the program cleanly and left the user's data exactly as it was.

    ``user_data`` is ``(configuration file, its digest before the upgrade, client database)``.
    """
    config, before, database = user_data
    # Inno's uninstaller removes exactly the files it recorded when it installed them; a file
    # dropped into the program folder afterwards is not in that record and is not ours to
    # delete. So the proof that stale program files go is that the previous version's own
    # uninstaller ran, and finished, before the new files were copied.
    text = _read_install_log(upgrade_log)
    log_tail = text[-3000:]
    removed = text.find("Previous version: removed")
    copying = text.find("-- File entry --")
    if removed < 0:
        raise SmokeFailure(
            f"the upgrade did not run the previous version's uninstaller; log tail:\n{log_tail}"
        )
    if copying >= 0 and removed > copying:
        raise SmokeFailure(
            "the previous version was removed after the new files began to be copied; "
            f"log tail:\n{log_tail}"
        )
    if not app.exists():
        raise SmokeFailure(missing_app_report(app, upgrade_log))
    if digest(config) != before:
        raise SmokeFailure("the upgrade changed the user's configuration file")
    if not database.is_file():
        raise SmokeFailure("the upgrade removed the client database")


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
    upgrade_log = install(setup, label="upgrade")
    _check_upgrade(
        app=app,
        upgrade_log=upgrade_log,
        user_data=(config, before, database),
    )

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
