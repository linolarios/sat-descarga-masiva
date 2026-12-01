// M6-DESKTOP-P1 — menu activation → application command, and the exit handshake.
//
// `app.js` is untouched by this milestone: it moves the pointer and dispatches
// `menu:activate` with the row's `data-key`, exactly as P0 shipped. This module is
// the only place that knows an activation is an *application command*, and the only
// place that knows `S` closes the window — for `S` the bridge answers
// `{"action": "exit"}` and the application is never asked anything.
//
// Only an `exit` answer may call `shutdown`: a deferred command, a refusal and an
// error must never start a teardown, so the check is explicit rather than a default.
//
// Failures are shown on the existing status line (`ERROR: <code>`), captured from
// the page at load so no copy is duplicated here. Nothing is added to the DOM, and
// the status line is only written on failure, so a healthy surface renders exactly
// as the P0 design does.
(function () {
  "use strict";

  var bridge = window.SatBridge;
  var statusLine = document.querySelector(".status-label");
  var statusText = statusLine ? statusLine.textContent : "";

  function showStatus(text) {
    if (statusLine) statusLine.textContent = text;
  }

  function fail(code) {
    showStatus("ERROR: " + code);
  }

  function activate(key) {
    return bridge
      .invoke("activate_menu", { key: key })
      .then(function (result) {
        showStatus(statusText);
        if (result && result.action === "exit") {
          // The one and only path that may ask for the window to close.
          return bridge.invoke("shutdown", {});
        }
        if (result && result.action === "rejected") fail("NO DISPONIBLE");
        return result;
      })
      .catch(function (error) {
        fail((error && error.code) || "SIN CONEXION");
      });
  }

  document.addEventListener("menu:activate", function (event) {
    var key = event.detail && event.detail.key;
    if (key) activate(key);
  });

  // The surface reads the application state once at boot: a window that never asks
  // is a window nobody knows the state of. The answer (and the transport that gave
  // it) is recorded as attributes, which render nothing — the P0 design is untouched,
  // and a person debugging a stuck window can see what actually answered.
  function boot() {
    bridge
      .invoke("get_app_state", {})
      .then(function (state) {
        var commands = state && state.commands ? state.commands : [];
        document.documentElement.setAttribute("data-sat-mode", bridge.mode);
        document.documentElement.setAttribute("data-sat-bridge", "ready");
        document.documentElement.setAttribute("data-sat-commands", commands.join(","));
      })
      .catch(function (error) {
        document.documentElement.setAttribute("data-sat-bridge", "unavailable");
        fail((error && error.code) || "SIN CONEXION");
      });
  }

  if (bridge.mode === "none") {
    // A static snapshot has no backend *by design*: that is not a failure, and it must
    // not paint an error over the design. The file:// snapshot stays pixel-identical.
    document.documentElement.setAttribute("data-sat-bridge", "static");
    document.documentElement.setAttribute("data-sat-mode", bridge.mode);
  } else {
    bridge.ready.then(boot, function (error) {
      document.documentElement.setAttribute("data-sat-bridge", "unavailable");
      fail((error && error.code) || "SIN CONEXION");
    });
  }

  window.__satMenu = { activate: activate };
})();
