"""Loopback HTTP transport for the desktop surface (development and E2E only).

The native host hands the staged page to pywebview; everything else gets the same
page over ``127.0.0.1`` so the frontend, the bridge and the provider can be driven
end to end without a GUI. Three properties make that safe enough to run on the
machine a person is working on:

- **loopback only, ephemeral port** — no interface is exposed, no fixed port is
  claimed, and a ``Host``/``Origin`` check refuses a request that was addressed to
  something other than this loopback server (DNS rebinding is otherwise enough to
  reach a local port from a hostile page);
- **a launch token** written into the staged ``transport-config.js`` and required on
  every ``/api/*`` call, so another local page cannot drive the bridge just because
  it can reach the port;
- **a staged root containing only the runtime allowlist** — ``/design/...``,
  ``/tools/...``, ``/test/...`` and traversal do not need a rule to be excluded:
  they were never copied.

Lifecycle is deliberately two-event. The bridge asks; the server decides when it is
safe to stop:

    bridge --on_close_requested--> shutdown_requested.set()
    handler: write+flush the HTTP response, confirm_closed(), stop.set()
    accept loop: sees stop, server_close(), thread ends

The response is written and flushed *before* ``confirm_closed()`` because
``ThreadingHTTPServer`` runs handlers on daemon threads: closing the socket first
could truncate the body. Nothing here may call ``server.shutdown()`` from a handler
— it waits for the loop the handler is running inside.
"""

from __future__ import annotations

import json
import shutil
import threading
from collections.abc import Callable, Mapping
from enum import StrEnum
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final
from urllib.parse import unquote, urlsplit

from sat_descarga_masiva.application.ports.desktop import AppStateProvider
from sat_descarga_masiva.application.ports.desktop_progress import ProgressChannel
from sat_descarga_masiva.application.ports.desktop_screens import ScreenProvider
from sat_descarga_masiva.desktop.api import WebViewApi
from sat_descarga_masiva.desktop.bridge import DesktopBridge
from sat_descarga_masiva.desktop.contract import INVALID_PARAMS, OPERATION_FAILED, failure

__all__ = [
    "API_PREFIX",
    "DevServerHandle",
    "DevServerShutdownTimeout",
    "DevServerState",
    "serve",
]

#: Where the bridge methods are mounted.
API_PREFIX: Final[str] = "/api"

#: No request body is allowed to be larger than this: the four methods take a key.
MAX_BODY_BYTES: Final[int] = 64 * 1024

#: One accept-loop tick. The loop must notice `stop` without an extra thread.
ACCEPT_TICK_SECONDS: Final[float] = 0.05

#: The only address this server binds to.
LOOPBACK: Final[str] = "127.0.0.1"

#: Host header values that can legitimately name this server.
LOOPBACK_HOSTS: Final[tuple[str, ...]] = ("127.0.0.1", "localhost", "::1")

SERVING_THREAD_NAME: Final[str] = "desktop-devserver"

_CONTENT_TYPES: Final[Mapping[str, str]] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".ttf": "font/ttf",
    ".json": "application/json",
}


class DevServerState(StrEnum):
    """The handle's teardown state — ``STOP_FAILED`` is what makes ``close()`` retryable."""

    OPEN = "open"
    CLOSING = "closing"
    STOP_FAILED = "stop_failed"
    CLOSED = "closed"


class DevServerShutdownTimeout(RuntimeError):
    """The serving thread did not stop within the timeout.

    The server may still be alive, so the staged directory is **not** removed: a live
    thread may still be serving files out of it. ``close()`` can be called again —
    from ``STOP_FAILED`` it retries the join and then finishes the cleanup.
    """

    def __init__(self, timeout: float, thread: threading.Thread) -> None:
        super().__init__(
            f"{thread.name} did not stop within {timeout}s; the staged directory is preserved "
            f"(state={DevServerState.STOP_FAILED.value}); call close() again to retry"
        )
        self.timeout = timeout
        self.thread = thread


class _DevHTTPServer(ThreadingHTTPServer):
    """The staged surface over loopback. One instance per serve() call."""

    daemon_threads = True  # stdlib request threads; not ours to join
    allow_reuse_address = True

    def __init__(  # noqa: PLR0913 (each argument is one collaborator of the transport)
        self,
        address: tuple[str, int],
        *,
        staged_dir: Path,
        token: str,
        api: WebViewApi,
        bridge: DesktopBridge,
        shutdown_requested: threading.Event,
        stop: threading.Event,
    ) -> None:
        super().__init__(address, _Handler)
        self.staged_dir = staged_dir
        self.token = token
        self.api = api
        self.bridge = bridge
        self.shutdown_requested = shutdown_requested
        self.stop = stop
        self.timeout = ACCEPT_TICK_SECONDS

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Swallow: a dev server's stderr is not an audit log, and a handler fault is
        already answered with a 500 envelope by the handler itself."""


def _serve_shutdown(
    bridge: DesktopBridge,
    request_id: str,
    params: Mapping[str, object],
    *,
    write_response: Callable[[dict[str, Any]], None],
) -> None:
    """The shutdown ordering, in one testable place.

    Intent → response bytes → closure confirmation; the caller then sets ``stop``.
    This way round is what guarantees the body is flushed before the socket can be
    closed, and it is the only ordering the server can observe: ``flush()`` means
    "the bytes left this process", never "the client read them".
    """
    write_response(bridge.request_shutdown(request_id, params))
    bridge.confirm_closed()


class _Handler(BaseHTTPRequestHandler):
    """Static files for the staged surface; four POSTs for the bridge."""

    server: _DevHTTPServer
    protocol_version = "HTTP/1.1"

    # --- plumbing -----------------------------------------------------------

    def log_message(self, format: str, *args: Any) -> None:
        """No access log: this server lives for seconds and stderr is the user's."""

    def _guarded(self, action: Callable[[], None]) -> None:
        try:
            action()
        except Exception:
            # A handler fault is a transport fault: answer 500 and keep the envelope
            # vocabulary honest. The traceback never reaches the page.
            self._send_envelope(HTTPStatus.INTERNAL_SERVER_ERROR, failure("", OPERATION_FAILED))

    def _send(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def _send_envelope(self, status: HTTPStatus, envelope: dict[str, Any]) -> None:
        self._send(status, "application/json", json.dumps(envelope).encode("utf-8"))

    def _write_json(self, envelope: dict[str, Any]) -> None:
        """The shutdown handler's write hook: status 200 and a flushed body."""
        self._send_envelope(HTTPStatus.OK, envelope)

    def _path(self) -> str:
        return unquote(urlsplit(self.path).path)

    # --- GET: the staged files ---------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        self._guarded(self._get)

    def _get(self) -> None:
        if not self._host_allowed():
            self._send_envelope(HTTPStatus.FORBIDDEN, failure("", INVALID_PARAMS))
            return
        requested = self._path()
        if requested.startswith(f"{API_PREFIX}/") or requested == API_PREFIX:
            self._send_envelope(HTTPStatus.METHOD_NOT_ALLOWED, failure("", INVALID_PARAMS))
            return
        relative = "index.html" if requested in ("/", "/index.html") else requested.lstrip("/")
        target = self._resolve(relative)
        if target is None:
            self._send_envelope(HTTPStatus.NOT_FOUND, failure("", INVALID_PARAMS))
            return
        self._send(
            HTTPStatus.OK,
            _CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream"),
            target.read_bytes(),
        )

    def _resolve(self, relative: str) -> Path | None:
        """A file inside the staged root, or ``None`` — never anything else."""
        if not relative or ".." in Path(relative).parts:
            return None
        root = self.server.staged_dir.resolve()
        candidate = (root / relative).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        return candidate

    def _host_allowed(self) -> bool:
        # `127.0.0.1:51234`, `localhost:51234`, `[::1]:51234` — anything else is a
        # request addressed to a name this server does not answer to (DNS rebinding).
        host = self.headers.get("Host") or ""
        host = host.rsplit(":", maxsplit=1)[0].strip("[]")
        return host in LOOPBACK_HOSTS

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True  # a non-browser client (tests, curl) sends no Origin
        port = self.server.server_address[1]
        return origin in {f"http://{host}:{port}" for host in LOOPBACK_HOSTS}

    # --- POST: the bridge ---------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        self._guarded(self._post)

    def _refuse(self, status: HTTPStatus, code: str) -> None:
        """A transport refusal: the HTTP status carries the reason, and the envelope
        keeps the four-code vocabulary with no request id (nothing was dispatched)."""
        self._send_envelope(status, failure("", code))

    def _post(self) -> None:  # noqa: PLR0911 (one return per refusal: clearer than a status var)
        if not (self._host_allowed() and self._origin_allowed()):
            self._refuse(HTTPStatus.FORBIDDEN, INVALID_PARAMS)
            return
        if self.headers.get("X-Sat-Token") != self.server.token:
            self._refuse(HTTPStatus.FORBIDDEN, INVALID_PARAMS)
            return
        if not self._path().startswith(f"{API_PREFIX}/"):
            self._refuse(HTTPStatus.NOT_FOUND, INVALID_PARAMS)
            return
        if not self._content_type_ok():
            self._refuse(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, INVALID_PARAMS)
            return
        length = self._content_length()
        if length is None:
            self._refuse(HTTPStatus.LENGTH_REQUIRED, INVALID_PARAMS)
            return
        if length > MAX_BODY_BYTES:
            self._refuse(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, INVALID_PARAMS)
            return
        payload = self._json_body(length)
        if payload is None:
            self._refuse(HTTPStatus.BAD_REQUEST, INVALID_PARAMS)
            return
        request_id = payload.get("id")
        if not isinstance(request_id, str) or not request_id:
            self._refuse(HTTPStatus.BAD_REQUEST, INVALID_PARAMS)
            return

        method = self._path()[len(API_PREFIX) + 1 :]
        params = payload.get("params")
        if not isinstance(params, Mapping):
            self._refuse(HTTPStatus.BAD_REQUEST, INVALID_PARAMS)
            return

        if method == "shutdown":
            self._shutdown(request_id, params)
            return
        handler = getattr(self.server.api, method, None)
        if handler is None:
            self._refuse(HTTPStatus.NOT_FOUND, INVALID_PARAMS)
            return
        self._write_json(handler(request_id, params))

    def _shutdown(self, request_id: str, params: Mapping[str, object]) -> None:
        """Answer first, then confirm and stop — in that order, on purpose."""
        _serve_shutdown(self.server.bridge, request_id, params, write_response=self._write_json)
        self.server.stop.set()
        self.close_connection = True

    def _content_type_ok(self) -> bool:
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        return content_type == "application/json"

    def _content_length(self) -> int | None:
        raw = self.headers.get("Content-Length")
        if raw is None:
            return None
        try:
            length = int(raw)
        except ValueError:
            return None
        return length if length >= 0 else None

    def _json_body(self, length: int) -> dict[str, Any] | None:
        try:
            parsed = json.loads(self.rfile.read(length) or b"null")
        except (ValueError, OSError):
            return None
        return parsed if isinstance(parsed, dict) else None


class DevServerHandle:
    """Owns teardown: the stop events, the join, and the staging cleanup.

    ``close()`` is serialized by a **blocking** lock held across the whole
    teardown. A non-blocking attempt would let a second caller report success while
    the first was still joining, which is the one thing this object exists to
    prevent.

    The staged directory is removed only after the serving thread is provably gone:
    an expired join leaves it in place (``STOP_FAILED``) so a live thread can keep
    serving, and a retry finishes the job. Cleanup lives in exactly one place, so
    "who deleted the files" has one answer.
    """

    def __init__(  # noqa: PLR0913 (the teardown's whole state, handed over once, fully built)
        self,
        *,
        port: int,
        token: str,
        bridge: DesktopBridge,
        shutdown_requested: threading.Event,
        stop: threading.Event,
        server: _DevHTTPServer,
        staged_dir: Path,
        thread: threading.Thread,
        signal: Callable[[], None],
    ) -> None:
        self._port = port
        self._token = token
        self._bridge = bridge
        self._signal = signal
        self._shutdown_requested = shutdown_requested
        self._stop = stop
        self._server = server
        self._staged_dir: Path | None = staged_dir
        self._thread = thread
        self._lifecycle = threading.Lock()
        self._state = DevServerState.OPEN

    # --- introspection ------------------------------------------------------

    @property
    def port(self) -> int:
        """The ephemeral port actually bound."""
        return self._port

    @property
    def token(self) -> str:
        """The launch token every ``/api/*`` call must carry."""
        return self._token

    @property
    def bridge(self) -> DesktopBridge:
        return self._bridge

    @property
    def state(self) -> DevServerState:
        return self._state

    @property
    def closed(self) -> bool:
        """Lock-free snapshot: a poll must not block on a join in progress."""
        return self._state is DevServerState.CLOSED

    @property
    def staged_dir(self) -> Path | None:
        """``None`` once the staging root has been removed."""
        return self._staged_dir

    @property
    def thread(self) -> threading.Thread:
        return self._thread

    @property
    def shutdown_requested(self) -> threading.Event:
        """The intent signal the bridge's callback raises (read-only, for teardown tests)."""
        return self._shutdown_requested

    # --- lifecycle ----------------------------------------------------------

    def request_stop(self) -> None:
        """The injected callback, as the handle's own public verb: intent, nothing else.

        It does **not** stop the loop, close the socket or touch teardown state. The
        response for the request that asked to stop has not been written yet at this
        point, so stopping here would risk a truncated body; the handler promotes the
        intent to ``stop`` once the bytes are out.
        """
        self._signal()

    def wait(self, timeout: float | None = None) -> None:
        """Block until the serving thread ends (the composition root's dev mode)."""
        self._thread.join(timeout)

    def close(self, *, timeout: float = 5.0) -> None:
        """Stop the server and remove the staging root. Idempotent, retryable.

        Raises ``DevServerShutdownTimeout`` when the thread outlives ``timeout``: in
        that case nothing is deleted and the state is ``STOP_FAILED``, so calling
        ``close()`` again retries instead of pretending the teardown happened.
        """
        if threading.current_thread() is self._thread:
            raise RuntimeError("DevServerHandle.close() must not run on the serving thread")

        with self._lifecycle:
            if self._state is DevServerState.CLOSED:
                return
            self._state = DevServerState.CLOSING
            self._stop.set()
            if self._thread.is_alive():
                self._thread.join(timeout)
            if self._thread.is_alive():
                self._state = DevServerState.STOP_FAILED
                raise DevServerShutdownTimeout(timeout, self._thread)
            # The thread is gone, so its `finally` already ran server_close(): the
            # socket is closed by the loop and never by this method.
            self._state = DevServerState.CLOSED
            self._remove_staging()

    def _remove_staging(self) -> None:
        """Delete the staging root, once, only after the serving thread is proven dead."""
        if self._staged_dir is None:
            return
        shutil.rmtree(self._staged_dir)
        self._staged_dir = None


def _accept_loop(server: _DevHTTPServer, stop: threading.Event) -> None:
    """Accept until asked to stop, then close the socket — the sole owner of it."""
    try:
        while not stop.is_set():
            server.handle_request()
    finally:
        server.server_close()


def serve(  # noqa: PLR0913 (each argument is one collaborator of the transport)
    provider: AppStateProvider,
    *,
    staged_dir: Path,
    token: str,
    port: int = 0,
    host: str = LOOPBACK,
    screens: ScreenProvider | None = None,
    progress: ProgressChannel | None = None,
) -> DevServerHandle:
    """Serve a staged surface on loopback until it is asked to stop.

    Construction order is the contract: events exist before the callback, the
    callback exists before the bridge, and the handle exists before the thread. The
    callback closes over the events only, so nothing can reach a half-built handle.

    ``screens`` is the menu's data source, injected by the composition root. It is
    keyword-only and optional so a surface with no screens (the P1 shell tests, the
    browser specs that only exercise the menu) needs no stub to exist.
    """
    shutdown_requested = threading.Event()
    stop = threading.Event()

    def request_stop() -> None:
        shutdown_requested.set()

    bridge = DesktopBridge(
        provider, screens=screens, progress=progress, on_close_requested=request_stop
    )
    api = WebViewApi(bridge)
    server = _DevHTTPServer(
        (host, port),
        staged_dir=staged_dir,
        token=token,
        api=api,
        bridge=bridge,
        shutdown_requested=shutdown_requested,
        stop=stop,
    )
    handle = DevServerHandle(
        port=server.server_address[1],
        token=token,
        bridge=bridge,
        signal=request_stop,
        shutdown_requested=shutdown_requested,
        stop=stop,
        server=server,
        staged_dir=staged_dir,
        thread=threading.Thread(
            target=_accept_loop,
            args=(server, stop),
            name=SERVING_THREAD_NAME,
            daemon=False,
        ),
    )
    handle.thread.start()
    return handle
