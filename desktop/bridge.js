// M6-DESKTOP-P1 — the surface's transport: one envelope, three explicit modes.
//
// The transport is *selected*, never sniffed. `transport-config.js` (rewritten at
// launch) says which one it is:
//
//   pywebview  → window.pywebview.api[method](id, params)   (native window)
//   http       → POST {base}/{method} with the launch token (loopback dev server)
//   none       → no backend at all (static snapshot of the P0 design)
//
// There is no fallback chain. A surface that silently tried another transport
// would hide the fact that the one it was launched with is not working, so a
// failure to reach the configured transport rejects with BACKEND_UNAVAILABLE and
// stays there.
//
// Every call carries a request id and every answer must echo it back; the client
// rejects an envelope that does not. That is what keeps a late answer from being
// mistaken for the current one once P2 adds real, slow operations.
(function () {
  "use strict";

  var config = window.__SAT_TRANSPORT__ || { mode: "none" };
  var MODE = config.mode;
  var READY_TIMEOUT_MS = config.readyTimeout || 3000;
  var counter = 0;

  function nextId() {
    counter += 1;
    return "r-" + counter;
  }

  function bridgeError(code, message) {
    var error = new Error(message || code);
    error.name = "SatBridgeError";
    error.code = code;
    return error;
  }

  function unavailable() {
    return bridgeError("BACKEND_UNAVAILABLE");
  }

  // --- readiness ------------------------------------------------------------
  //
  // pywebview injects `window.pywebview` when its API is ready, and fires
  // `pywebviewready` at the same moment. Both orders happen in practice: the API
  // can be there before this script runs, and the event can fire before the
  // listener exists. So: check, listen, and check again — then time out.
  function whenReady() {
    return new Promise(function (resolve, reject) {
      var timer = null;
      var settled = false;

      function apiReady() {
        return !!(window.pywebview && window.pywebview.api);
      }

      function finish(ok) {
        if (settled) return;
        settled = true;
        window.removeEventListener("pywebviewready", onEvent);
        if (timer !== null) clearTimeout(timer);
        if (ok) resolve();
        else reject(unavailable());
      }

      function onEvent() {
        if (apiReady()) finish(true);
      }

      if (apiReady()) {
        finish(true);
        return;
      }
      window.addEventListener("pywebviewready", onEvent);
      if (apiReady()) finish(true); // the event may already have fired
      timer = setTimeout(function () {
        finish(false);
      }, READY_TIMEOUT_MS);
    });
  }

  // --- transports -----------------------------------------------------------

  function sendNative(method, id, params) {
    return whenReady().then(function () {
      var api = window.pywebview.api;
      if (typeof api[method] !== "function") throw bridgeError("UNKNOWN_METHOD");
      return Promise.resolve(api[method](id, params));
    });
  }

  function sendHttp(method, id, params) {
    var url = (config.base || "/api") + "/" + method;
    var headers = { "Content-Type": "application/json" };
    if (config.token) headers["X-Sat-Token"] = config.token;
    return fetch(url, {
      method: "POST",
      headers: headers,
      body: JSON.stringify({ id: id, params: params || {} })
    }).then(
      function (response) {
        // A non-2xx answer is a transport refusal (token, origin, size, method),
        // not an application answer: the envelope never exists in that case.
        if (!response.ok) throw unavailable();
        return response.json();
      },
      function () {
        throw unavailable();
      }
    );
  }

  function sendStub(method, id, params) {
    // Test-only mode, reachable only from desktop/test/ pages: the staged runtime
    // never contains it, and the launcher never writes it.
    var stub = window.__SAT_STUB__;
    if (typeof stub !== "function") throw unavailable();
    return Promise.resolve(stub(method, id, params));
  }

  function send(method, id, params) {
    if (MODE === "pywebview") return sendNative(method, id, params);
    if (MODE === "http") return sendHttp(method, id, params);
    if (MODE === "stub") return sendStub(method, id, params);
    return Promise.reject(unavailable()); // {mode:"none"} — nothing to talk to
  }

  // --- the client -----------------------------------------------------------

  function invoke(method, params) {
    var id = nextId();
    var request;
    try {
      request = send(method, id, params);
    } catch (error) {
      // Every transport failure is a rejection, never a synchronous throw: a caller
      // that writes `.then(...)` must not have to wrap the call in a try as well.
      return Promise.reject(error);
    }
    return request.then(function (envelope) {
      if (!envelope || typeof envelope !== "object") throw unavailable();
      if (envelope.id !== id) throw bridgeError("OPERATION_FAILED", "request id mismatch");
      if (envelope.ok === true) {
        var payload = envelope.result || {};
        payload.id = envelope.id;
        return payload;
      }
      var error = envelope.error || {};
      throw bridgeError(error.code || "OPERATION_FAILED", error.message);
    });
  }

  var ready;
  if (MODE === "pywebview") ready = whenReady();
  else ready = Promise.resolve(); // http/stub answer immediately; "none" has no backend

  window.SatBridge = {
    mode: MODE,
    ready: ready,
    invoke: invoke
  };
})();
