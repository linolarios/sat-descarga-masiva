"""M6-DESKTOP-P1: the loopback transport, its security, and its teardown.

The dev server exists so the real frontend, the real bridge and the real provider can
be driven end to end without a GUI. That makes it the one part of this milestone that
opens a socket, so it is tested the way a socket deserves:

- **loopback only** — a foreign ``Host`` (DNS rebinding) or a foreign ``Origin`` is
  refused, because a page from elsewhere reaching a local port must not be able to
  drive the bridge;
- **a launch token** — present on every ``/api/*`` call or nothing happens;
- **transport validation** — POST only, JSON only, ≤ 64 KiB, a string id, object
  params, four routes;
- **nothing but the staged allowlist** — ``/design/...``, ``/tools/...``,
  ``/test/...`` and traversal are unreachable because those files were never staged.

Teardown is where the subtle bugs live, so the ordering is asserted rather than
assumed: intent → response bytes → ``confirm_closed()`` → ``stop`` → loop exit →
``server_close()``. The handle serializes concurrent ``close()`` calls with a blocking
lock, refuses to delete the staging root while the serving thread is alive, and leaves
``STOP_FAILED`` retryable instead of reporting a closure that did not happen.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
from pathlib import Path
from typing import Any

import pytest

from sat_descarga_masiva.application.ports.desktop import AppCommand, CommandResult
from sat_descarga_masiva.desktop import devserver
from sat_descarga_masiva.desktop.bridge import DesktopBridge
from sat_descarga_masiva.desktop.demo import DemoAppStateProvider
from sat_descarga_masiva.desktop.devserver import (
    MAX_BODY_BYTES,
    SERVING_THREAD_NAME,
    DevServerHandle,
    DevServerShutdownTimeout,
    DevServerState,
    _serve_shutdown,
    serve,
)
from sat_descarga_masiva.desktop.runtime_assets import TransportConfig, stage_runtime_assets

TOKEN = "tok-fixed-for-tests"
API = "/api"


class _RaisingProvider:
    """A provider whose every answer is a defect — the transport must still answer."""

    def app_state(self) -> Any:
        raise RuntimeError("provider exploded: /secret/path/traceback")

    def execute(self, command: AppCommand) -> CommandResult:
        raise RuntimeError("provider exploded: /secret/path/traceback")


def _stage(tmp_path: Path, token: str = TOKEN) -> Path:
    return stage_runtime_assets(
        tmp_path / "staged",
        transport=TransportConfig.http(base=API, token=token),
    )


@pytest.fixture()
def handle(tmp_path: Path) -> Any:
    staged = _stage(tmp_path)
    server = serve(DemoAppStateProvider(), staged_dir=staged, token=TOKEN)
    try:
        yield server
    finally:
        server.close()


@pytest.fixture()
def failing_handle(tmp_path: Path) -> Any:
    staged = _stage(tmp_path)
    server = serve(_RaisingProvider(), staged_dir=staged, token=TOKEN)
    try:
        yield server
    finally:
        server.close()


def _request(
    handle: DevServerHandle,
    method: str,
    path: str,
    *,
    body: Any = None,
    headers: dict[str, str] | None = None,
    token: str | None = TOKEN,
) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", handle.port, timeout=5)
    sent = dict(headers or {})
    if token is not None:
        sent["X-Sat-Token"] = token
    payload: bytes | None = None
    if body is not None:
        payload = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        sent.setdefault("Content-Type", "application/json")
        sent["Content-Length"] = str(len(payload))
    try:
        connection.request(method, path, body=payload, headers=sent)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def _call(
    handle: DevServerHandle, method: str, params: Any, request_id: str = "r-1"
) -> tuple[int, Any]:
    status, _, body = _request(
        handle, "POST", f"{API}/{method}", body={"id": request_id, "params": params}
    )
    return status, json.loads(body)


def _wait_until(predicate: Any, timeout: float = 2.0) -> bool:
    """Poll a predicate: teardown finishes on another thread, so timing is real."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# --- where it listens -------------------------------------------------------


def test_the_server_binds_loopback_on_an_ephemeral_port(handle: DevServerHandle) -> None:
    assert handle.port > 0
    assert handle.thread.name == SERVING_THREAD_NAME
    assert handle.thread.daemon is False, "a daemon serving thread could die mid-response"


# --- security ---------------------------------------------------------------


def test_a_request_addressed_to_another_host_is_forbidden(handle: DevServerHandle) -> None:
    status, _, _ = _request(
        handle,
        "POST",
        f"{API}/ping",
        body={"id": "r-1", "params": {}},
        headers={"Host": "evil.example"},
    )

    assert status == http.client.FORBIDDEN


def test_a_foreign_origin_is_forbidden(handle: DevServerHandle) -> None:
    status, _, _ = _request(
        handle,
        "POST",
        f"{API}/ping",
        body={"id": "r-1", "params": {}},
        headers={"Origin": "http://evil.example"},
    )

    assert status == http.client.FORBIDDEN


def test_the_server_own_origin_is_accepted(handle: DevServerHandle) -> None:
    status, _, _ = _request(
        handle,
        "POST",
        f"{API}/ping",
        body={"id": "r-1", "params": {}},
        headers={"Origin": f"http://127.0.0.1:{handle.port}"},
    )

    assert status == http.client.OK


@pytest.mark.parametrize("token", [None, "", "otro-token"])
def test_a_call_without_the_launch_token_is_forbidden(
    handle: DevServerHandle, token: str | None
) -> None:
    status, _, _ = _request(
        handle, "POST", f"{API}/ping", body={"id": "r-1", "params": {}}, token=token
    )

    assert status == http.client.FORBIDDEN


def test_a_non_json_content_type_is_unsupported(handle: DevServerHandle) -> None:
    status, _, _ = _request(
        handle,
        "POST",
        f"{API}/ping",
        body=b"id=r-1",
        headers={"Content-Type": "text/plain", "Content-Length": "6"},
    )

    assert status == http.client.UNSUPPORTED_MEDIA_TYPE


def test_a_body_over_the_limit_is_refused(handle: DevServerHandle) -> None:
    oversized = b"x" * (MAX_BODY_BYTES + 1)
    status, _, _ = _request(
        handle,
        "POST",
        f"{API}/ping",
        body=oversized,
        headers={"Content-Type": "application/json", "Content-Length": str(len(oversized))},
    )

    assert status == 413


def test_malformed_json_is_a_bad_request(handle: DevServerHandle) -> None:
    status, _, _ = _request(
        handle,
        "POST",
        f"{API}/ping",
        body=b"{not json",
        headers={"Content-Type": "application/json", "Content-Length": "9"},
    )

    assert status == http.client.BAD_REQUEST


@pytest.mark.parametrize(
    "payload",
    [
        {"params": {}},
        {"id": "", "params": {}},
        {"id": 7, "params": {}},
        {"id": "r-1", "params": None},
        {"id": "r-1", "params": [1, 2]},
        {"id": "r-1", "params": "key=D"},
    ],
)
def test_a_payload_without_a_string_id_and_object_params_is_a_bad_request(
    handle: DevServerHandle, payload: dict[str, Any]
) -> None:
    status, _, _ = _request(handle, "POST", f"{API}/ping", body=payload)

    assert status == http.client.BAD_REQUEST


def test_an_unknown_route_is_not_found(handle: DevServerHandle) -> None:
    status, _, body = _request(
        handle, "POST", f"{API}/close_the_window", body={"id": "r-1", "params": {}}
    )

    assert status == http.client.NOT_FOUND
    assert json.loads(body)["ok"] is False


def test_a_get_on_a_bridge_route_is_method_not_allowed(handle: DevServerHandle) -> None:
    status, _, _ = _request(handle, "GET", f"{API}/ping")

    assert status == http.client.METHOD_NOT_ALLOWED


# --- the staged files -------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/", "text/html; charset=utf-8"),
        ("/index.html", "text/html; charset=utf-8"),
        ("/styles.css", "text/css; charset=utf-8"),
        ("/app.js", "text/javascript; charset=utf-8"),
        ("/bridge.js", "text/javascript; charset=utf-8"),
        ("/menu-actions.js", "text/javascript; charset=utf-8"),
        ("/transport-config.js", "text/javascript; charset=utf-8"),
        ("/assets/fonts/PerfectDOSVGA437Win.ttf", "font/ttf"),
    ],
)
def test_the_staged_files_are_served_with_their_types(
    handle: DevServerHandle, path: str, content_type: str
) -> None:
    status, headers, body = _request(handle, "GET", path, token=None)

    assert status == http.client.OK
    assert headers["Content-Type"] == content_type
    assert body


def test_the_index_is_the_p0_surface(handle: DevServerHandle) -> None:
    _, _, body = _request(handle, "GET", "/", token=None)

    assert b"SAT-CFDI CONTABILIDAD" in body
    assert b'data-key="S"' in body
    assert b"bridge.js" in body


def test_the_served_transport_config_carries_the_launch_token(handle: DevServerHandle) -> None:
    _, _, body = _request(handle, "GET", "/transport-config.js", token=None)

    # The file declares two globals (transport and clock); the transport is the first.
    match = re.search(r"window\.__SAT_TRANSPORT__\s*=\s*(\{.*?\});", body.decode("utf-8"))
    assert match is not None
    assert json.loads(match.group(1)) == {"mode": "http", "base": API, "token": TOKEN}


@pytest.mark.parametrize(
    "path",
    [
        "/design/evidence/candidate.png",
        "/design/MEASUREMENT_REPORT.md",
        "/tools/shoot.sh",
        "/test/bridge_spec_exit.html",
        "/test/fake-bridge.js",
        "/assets/fonts/PerfectDOSVGA437.ttf",
    ],
)
def test_a_design_artifact_is_not_reachable(handle: DevServerHandle, path: str) -> None:
    # Not "refused by a rule": the file was never staged, so there is nothing to serve.
    status, _, _ = _request(handle, "GET", path, token=None)

    assert status == http.client.NOT_FOUND


@pytest.mark.parametrize(
    "path",
    [
        "/../pyproject.toml",
        "/..%2fpyproject.toml",
        "/assets/../../pyproject.toml",
        "/%2e%2e/pyproject.toml",
        "/assets/../index.html",
    ],
)
def test_a_path_traversal_is_refused(handle: DevServerHandle, path: str) -> None:
    status, _, _ = _request(handle, "GET", path, token=None)

    assert status in (http.client.FORBIDDEN, http.client.NOT_FOUND)


# --- the bridge over http ---------------------------------------------------


def test_ping_round_trips_with_the_request_id(handle: DevServerHandle) -> None:
    status, envelope = _call(handle, "ping", {}, "r-42")

    assert status == http.client.OK
    assert envelope == {"id": "r-42", "ok": True, "result": {"pong": True, "state": "open"}}


def test_the_state_round_trips_as_plain_json(handle: DevServerHandle) -> None:
    _, envelope = _call(handle, "get_app_state", {})

    result = envelope["result"]
    assert result["ready"] is True
    assert result["client"] == {"name": "ACME SA DE CV", "rfc": None, "source": "profile"}
    assert result["commands"] == [
        "download_from_sat",
        "process_period",
        "history_and_status",
        "verify_system",
        "configure",
        "accounts",
    ]


def test_a_command_is_answered_as_deferred(handle: DevServerHandle) -> None:
    _, envelope = _call(handle, "activate_menu", {"key": "D"})

    assert envelope["result"] == {"action": "deferred", "message": None}


def test_the_exit_key_does_not_shut_the_server_down(handle: DevServerHandle) -> None:
    # `S` is answered, not acted on: only `shutdown` may stop the transport.
    _, envelope = _call(handle, "activate_menu", {"key": "S"})

    assert envelope["result"] == {"action": "exit"}
    assert _call(handle, "ping", {})[0] == http.client.OK
    assert handle.bridge.state.value == "open"


def test_an_unknown_key_is_invalid_params(handle: DevServerHandle) -> None:
    status, envelope = _call(handle, "activate_menu", {"key": "Z"})

    assert status == http.client.OK
    assert envelope["error"]["code"] == "INVALID_PARAMS"


def test_a_provider_failure_is_a_code_and_never_a_traceback(
    failing_handle: DevServerHandle,
) -> None:
    status, _, body = _request(
        failing_handle, "POST", f"{API}/get_app_state", body={"id": "r-1", "params": {}}
    )

    assert status == http.client.OK
    assert json.loads(body)["error"]["code"] == "OPERATION_FAILED"
    assert b"Traceback" not in body
    assert b"exploded" not in body


def test_a_handler_fault_answers_500_and_is_not_printed(failing_handle: DevServerHandle) -> None:
    class _Exploding:
        def ping(self, request_id: str, params: Any) -> dict[str, Any]:
            raise RuntimeError("handler exploded")

    failing_handle._server.api = _Exploding()  # noqa: SLF001 - the fault is injected here
    status, _, body = _request(
        failing_handle, "POST", f"{API}/ping", body={"id": "r-1", "params": {}}
    )

    assert status == http.client.INTERNAL_SERVER_ERROR
    assert json.loads(body)["error"]["code"] == "OPERATION_FAILED"


# --- lifecycle: intent, ordering, teardown ----------------------------------


def test_request_stop_only_signals_the_event(handle: DevServerHandle) -> None:
    # Intent, nothing else: the response for the request that asked to stop has not
    # been written yet, so stopping the loop here would risk a truncated body.
    handle.request_stop()

    assert handle.shutdown_requested.is_set()
    assert handle.state is DevServerState.OPEN
    assert handle.thread.is_alive()
    assert _call(handle, "ping", {})[0] == http.client.OK


def test_the_injected_callback_closes_over_events_only(handle: DevServerHandle) -> None:
    """No construction cycle: the bridge cannot reach the handle it will live in."""
    callback = handle.bridge._on_close_requested  # noqa: SLF001 - the seam under test
    cells = callback.__closure__ or ()
    contents = [cell.cell_contents for cell in cells]

    assert contents, "the callback must close over the devserver's events"
    assert all(isinstance(value, threading.Event) for value in contents), contents
    assert not any(isinstance(value, DevServerHandle) for value in contents)


def test_the_shutdown_order_is_intent_then_bytes_then_confirmation_then_stop() -> None:
    timeline: list[str] = []

    class _Bridge:
        def request_shutdown(self, request_id: str, params: Any) -> dict[str, Any]:
            timeline.append("request_shutdown")
            return {"id": request_id, "ok": True, "result": {"closing": True}}

        def confirm_closed(self) -> None:
            timeline.append("confirm_closed")

    _serve_shutdown(
        _Bridge(),  # type: ignore[arg-type]
        "r-1",
        {},
        write_response=lambda envelope: timeline.append("write"),
    )

    assert timeline == ["request_shutdown", "write", "confirm_closed"]


def test_the_shutdown_response_is_written_before_the_bridge_is_closed(
    handle: DevServerHandle,
) -> None:
    status, headers, body = _request(
        handle, "POST", f"{API}/shutdown", body={"id": "r-9", "params": {}}
    )

    assert status == http.client.OK
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"id": "r-9", "ok": True, "result": {"closing": True}}
    # The whole body arrived, which is what "written and flushed first" protects.
    assert handle.bridge.state.value in {"closing", "closed"}
    assert handle.thread.join(2.0) is None
    assert not handle.thread.is_alive()
    assert _wait_until(lambda: handle.bridge.state.value == "closed")


def test_close_after_a_shutdown_is_idempotent(handle: DevServerHandle) -> None:
    _request(handle, "POST", f"{API}/shutdown", body={"id": "r-1", "params": {}})
    handle.thread.join(2.0)

    handle.close()
    handle.close()

    assert handle.state is DevServerState.CLOSED
    assert handle.staged_dir is None


def test_close_is_idempotent_without_a_shutdown(handle: DevServerHandle) -> None:
    staged = handle.staged_dir
    assert staged is not None and staged.is_dir()

    handle.close()
    handle.close()

    assert handle.state is DevServerState.CLOSED
    assert handle.closed is True
    assert not staged.exists()
    assert not handle.thread.is_alive()


def test_close_refuses_to_run_on_the_serving_thread(handle: DevServerHandle) -> None:
    # A self-join would deadlock, so the guard must fire before any state is touched.
    handle._thread = threading.current_thread()  # simulate being the serving thread
    try:
        with pytest.raises(RuntimeError, match="serving thread"):
            handle.close()
    finally:
        handle._thread = next(
            thread for thread in threading.enumerate() if thread.name == SERVING_THREAD_NAME
        )

    assert handle.state is DevServerState.OPEN
    assert _call(handle, "ping", {})[0] == http.client.OK


def test_an_out_of_band_shutdown_request_does_not_stop_the_server(
    handle: DevServerHandle,
) -> None:
    # Without a request in flight nobody can finish the ordered teardown; the HTTP
    # route is the supported path and `close()` is the guaranteed one.
    handle.bridge.request_shutdown("r-1", {})

    assert handle.bridge.state.value == "closing"
    assert _call(handle, "ping", {})[0] == http.client.OK
    assert handle.thread.is_alive()


def test_a_repeated_shutdown_is_refused_once_closed(handle: DevServerHandle) -> None:
    handle.bridge.request_shutdown("r-1", {})
    handle.bridge.confirm_closed()

    assert handle.bridge.request_shutdown("r-2", {})["error"]["code"] == "BRIDGE_CLOSED"


# --- the teardown state machine, in isolation -------------------------------


class _FakeServer:
    """Counts socket closes, so "who closed it" stays answerable."""

    def __init__(self) -> None:
        self.closes = 0

    def server_close(self) -> None:
        self.closes += 1


class _FakeBridge:
    def __init__(self) -> None:
        self.confirmations = 0

    def confirm_closed(self) -> None:
        self.confirmations += 1


def _bare_handle(
    tmp_path: Path,
    *,
    stop: threading.Event,
    thread: threading.Thread,
    bridge: Any = None,
    server: Any = None,
) -> Any:
    """A handle around a thread the test controls — the state machine without HTTP."""
    staging = tmp_path / "bare-staged"
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return DevServerHandle(
        port=0,
        token="t",
        bridge=bridge if bridge is not None else DesktopBridge(DemoAppStateProvider()),
        signal=stop.set,
        shutdown_requested=threading.Event(),
        stop=stop,
        server=server if server is not None else _FakeServer(),
        staged_dir=staging,
        thread=thread,
    )


def _stop_aware_thread(stop: threading.Event) -> threading.Thread:
    return threading.Thread(target=lambda: stop.wait(5), name="fake-serving", daemon=False)


def _stubborn_thread(seconds: float = 0.4) -> threading.Thread:
    return threading.Thread(target=lambda: threading.Event().wait(seconds), name="stubborn")


def test_two_concurrent_closers_serialize_and_clean_up_once(tmp_path: Path) -> None:
    stop = threading.Event()
    thread = _stop_aware_thread(stop)
    thread.start()
    handle = _bare_handle(tmp_path, stop=stop, thread=thread)
    removals: list[int] = []
    original = handle._remove_staging
    handle._remove_staging = lambda: (removals.append(1), original())

    outcomes: list[str] = []

    def closer() -> None:
        handle.close()
        outcomes.append("closed")

    callers = [threading.Thread(target=closer) for _ in range(2)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join(5)

    assert outcomes == ["closed", "closed"]
    assert removals == [1], "exactly one caller performs the cleanup"
    assert handle.state is DevServerState.CLOSED
    assert not thread.is_alive()


def test_a_timed_out_join_preserves_the_staging_root(tmp_path: Path) -> None:
    thread = _stubborn_thread()
    thread.start()
    handle = _bare_handle(tmp_path, stop=threading.Event(), thread=thread)
    staged = handle.staged_dir

    with pytest.raises(DevServerShutdownTimeout) as caught:
        handle.close(timeout=0.02)

    assert "preserved" in str(caught.value)
    assert handle.state is DevServerState.STOP_FAILED
    assert handle.closed is False
    assert staged is not None and staged.is_dir(), "a live thread may still be serving"
    thread.join(5)
    assert not thread.is_alive()


def test_a_retry_after_the_thread_ends_finishes_the_cleanup(tmp_path: Path) -> None:
    thread = _stubborn_thread(0.15)
    thread.start()
    handle = _bare_handle(tmp_path, stop=threading.Event(), thread=thread)
    staged = handle.staged_dir
    with pytest.raises(DevServerShutdownTimeout):
        handle.close(timeout=0.01)
    thread.join(5)

    handle.close()

    assert handle.state is DevServerState.CLOSED
    assert handle.closed is True
    assert staged is not None and not staged.exists()


def test_two_successive_timeouts_leave_the_state_retryable(tmp_path: Path) -> None:
    thread = _stubborn_thread(0.3)
    thread.start()
    handle = _bare_handle(tmp_path, stop=threading.Event(), thread=thread)

    for _ in range(2):
        with pytest.raises(DevServerShutdownTimeout):
            handle.close(timeout=0.01)
        assert handle.state is DevServerState.STOP_FAILED
        assert handle.staged_dir is not None and handle.staged_dir.is_dir()

    thread.join(5)


def test_a_waiter_blocked_behind_a_timeout_also_fails(tmp_path: Path) -> None:
    # No false success: the second caller must not be told the surface closed.
    thread = _stubborn_thread(0.4)
    thread.start()
    handle = _bare_handle(tmp_path, stop=threading.Event(), thread=thread)
    failures: list[str] = []

    def closer() -> None:
        try:
            handle.close(timeout=0.05)
        except DevServerShutdownTimeout:
            failures.append("timeout")

    callers = [threading.Thread(target=closer) for _ in range(2)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join(5)

    assert failures == ["timeout", "timeout"]
    assert handle.closed is False
    thread.join(5)


def test_a_close_after_success_is_a_no_op(tmp_path: Path) -> None:
    stop = threading.Event()
    thread = _stop_aware_thread(stop)
    thread.start()
    handle = _bare_handle(tmp_path, stop=stop, thread=thread)
    removals: list[int] = []
    original = handle._remove_staging
    handle._remove_staging = lambda: (removals.append(1), original())

    handle.close()
    handle.close()
    handle.close()

    assert removals == [1]
    assert handle.state is DevServerState.CLOSED


def test_a_cleanup_error_propagates_once_and_the_state_is_closed(tmp_path: Path) -> None:
    stop = threading.Event()
    thread = _stop_aware_thread(stop)
    thread.start()
    handle = _bare_handle(tmp_path, stop=stop, thread=thread)

    def _boom(path: Path, *args: Any, **kwargs: Any) -> None:
        raise OSError("cannot remove the staging root")

    original = devserver.shutil.rmtree
    devserver.shutil.rmtree = _boom  # type: ignore[assignment]
    try:
        with pytest.raises(OSError, match="cannot remove"):
            handle.close()
    finally:
        devserver.shutil.rmtree = original  # type: ignore[assignment]

    assert handle.state is DevServerState.CLOSED, "the server is stopped; only cleanup failed"
    assert handle.close() is None


def test_close_makes_no_bridge_call_and_closes_no_socket(tmp_path: Path) -> None:
    stop = threading.Event()
    thread = _stop_aware_thread(stop)
    thread.start()
    bridge = _FakeBridge()
    server = _FakeServer()
    handle = _bare_handle(tmp_path, stop=stop, thread=thread, bridge=bridge, server=server)

    handle.close()

    assert bridge.confirmations == 0, "closure is the transport's job, not the handle's"
    assert server.closes == 0, "the accept loop owns server_close()"


def test_the_staging_root_survives_the_first_timeout_and_dies_with_the_retry(
    tmp_path: Path,
) -> None:
    """The one property the whole state machine exists for, stated end to end."""
    thread = _stubborn_thread(0.2)
    thread.start()
    handle = _bare_handle(tmp_path, stop=threading.Event(), thread=thread)
    staged = handle.staged_dir

    with pytest.raises(DevServerShutdownTimeout):
        handle.close(timeout=0.01)
    assert staged is not None and staged.is_dir()

    thread.join(5)
    handle.close()

    assert staged is not None and not staged.exists()
    assert handle.state is DevServerState.CLOSED
