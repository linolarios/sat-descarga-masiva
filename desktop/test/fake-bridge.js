// M6-DESKTOP-P1 — doubles for desktop/test/bridge_spec_*.html.
//
// These pages run the shipped bridge.js and menu-actions.js against fakes, in a real
// browser, because the properties under test are timing properties: an API that is
// already there, an event that arrives later, a transport that never answers. None
// of those can be proven from Python.
//
// Nothing here is part of the runtime: `desktop/test/` is not in the staging
// allowlist, so no shipped surface contains these doubles.
(function () {
  "use strict";

  function envelope(id, result) {
    return { id: id, ok: true, result: result };
  }

  function failure(id, code) {
    return { id: id, ok: false, error: { code: code, message: null } };
  }

  // A pywebview-shaped API that answers everything and records what it was asked.
  function pywebview(calls) {
    function answer(method) {
      return function (id, params) {
        calls.push(method + ":" + (params && params.key ? params.key : ""));
        if (method === "activate_menu" && params && String(params.key).toUpperCase() === "S") {
          return envelope(id, { action: "exit" });
        }
        if (method === "activate_menu") {
          return envelope(id, { action: "deferred", message: null });
        }
        if (method === "shutdown") return envelope(id, { closing: true });
        if (method === "get_app_state") return envelope(id, { ready: true });
        return envelope(id, { pong: true, state: "open" });
      };
    }
    return {
      api: {
        ping: answer("ping"),
        get_app_state: answer("get_app_state"),
        activate_menu: answer("activate_menu"),
        shutdown: answer("shutdown")
      }
    };
  }

  function installPyWebview(calls) {
    window.pywebview = pywebview(calls);
  }

  // Any read of window.pywebview throws: a transport that touches it fails loudly.
  function forbidPyWebview() {
    Object.defineProperty(window, "pywebview", {
      configurable: true,
      get: function () {
        throw new Error("window.pywebview was touched outside pywebview mode");
      }
    });
  }

  window.FakeBridge = {
    envelope: envelope,
    failure: failure,
    pywebview: pywebview,
    installPyWebview: installPyWebview,
    forbidPyWebview: forbidPyWebview
  };
})();
