// M6-DESKTOP-P1.1 — boot, activation, availability and the one status line.
//
// The division is deliberate and complete:
//
// - `app.js` owns the pointer, the keyboard, the mouse and the dispatch of
//   `menu:activate` — one event, whichever input produced it.
// - `render.js` owns what a wire value *looks like*.
// - this module owns what a keypress *means*, what the bridge is asked, and which of
//   the three outcomes is written on the status line.
//
// Only an `exit` answer may call `shutdown`: a deferred command, a refusal and an
// error must never start a teardown, so the check is explicit rather than a default.
//
// An activation the surface knows is unavailable never leaves the page: the gate below
// answers it locally. That is the whole of "inert" — there is no second path to
// `activate_menu`, and no path at all for a command the application did not offer.
(function () {
  "use strict";

  // Menu key → application command: the only place the frontend names a command.
  // `desktop/menu_map.py` owns the same mapping on the adapter side; a unit test reads
  // this literal and compares, so the two cannot drift apart.
  var COMMANDS = {
    D: "download_from_sat",
    P: "process_period",
    H: "history_and_status",
    V: "verify_system",
    C: "configure",
    A: "accounts"
  };

  //: The key that closes the window. Not a command: the adapter answers `exit`.
  var EXIT_KEY = "S";

  //: es-MX copy, in one place. `deferred` is not "done": P1 has no workflow behind a
  //: command, so the only truthful thing to say is that the work has not started.
  var DEFERRED = "EN DESARROLLO";
  var REFUSED = "NO DISPONIBLE";
  var OFFLINE = "SIN CONEXI\u00d3N";

  //: The four transport codes are a closed vocabulary (`contract.py`). Anything else — an
  //: exception object, a stray string — is reported as a lost connection rather than
  //: forwarded to the page as if it were part of the contract. A known code is a
  //: diagnostic, so it is named in Spanish here and never shown as a bare identifier.
  var ERRORS = {
    UNKNOWN_METHOD: "MÉTODO NO DISPONIBLE",
    INVALID_PARAMS: "PARÁMETROS INVÁLIDOS",
    OPERATION_FAILED: "ERROR AL PROCESAR",
    BRIDGE_CLOSED: "COMUNICACIÓN CERRADA"
  };

  var bridge = window.SatBridge;
  var render = window.SatRender;
  var root = document.documentElement;

  //: How long a transient message keeps the line before the state takes it back.
  //: Injectable so a test can pin the revert instead of racing it; production never
  //: defines the hook and the default stands.
  var FEEDBACK = window.__SAT_FEEDBACK__ || {};
  var REVERT_MS =
    typeof FEEDBACK.revertMs === "number" && FEEDBACK.revertMs > 0 ? FEEDBACK.revertMs : 2500;

  var available = []; //: the commands the last rendered state offered
  var timer = null; //: the pending revert
  var ticket = 0; //: the sequence the pending revert was armed under
  var busy = false; //: one activation in flight at a time

  function commandsOf(state) {
    if (!state || typeof state !== "object" || !Array.isArray(state.commands)) return [];
    return state.commands.filter(function (command) {
      return typeof command === "string";
    });
  }

  function words(value) {
    return typeof value === "string" && value.trim() ? value.trim() : null;
  }

  function isAvailable(key) {
    // `S` is lifecycle, not a command: closing the window must work even when the
    // bridge is dead, which is exactly when a person needs it.
    if (key === EXIT_KEY) return true;
    return available.indexOf(COMMANDS[key]) >= 0;
  }

  function errorCode(error) {
    var value = error && error.code;
    return typeof value === "string" ? value : null;
  }

  function failure(error) {
    var value = errorCode(error);
    if (value === null || value === "BACKEND_UNAVAILABLE") return OFFLINE;
    if (!Object.prototype.hasOwnProperty.call(ERRORS, value)) return OFFLINE;
    return ERRORS[value];
  }

  function outcome(result) {
    if (result && result.action === "deferred") return DEFERRED;
    if (result && result.action === "rejected") return words(result.message) || REFUSED;
    // An answer this build does not know is not a success, and must not say so.
    return REFUSED;
  }

  // --- the status line ------------------------------------------------------

  function clearTransient() {
    ticket += 1;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  }

  function show(message) {
    // A newer message owns the line until its own timer expires: `ticket` makes an
    // older timer a no-op even if the platform ran it late.
    clearTransient();
    var mine = ticket;
    render.notice(message);
    timer = setTimeout(function () {
      timer = null;
      if (mine === ticket) render.restore();
    }, REVERT_MS);
  }

  // --- activation -----------------------------------------------------------

  function activate(key) {
    if (busy) return Promise.resolve(null);
    if (!isAvailable(key)) {
      show(REFUSED);
      return Promise.resolve(null);
    }
    busy = true;
    return bridge
      .invoke("activate_menu", { key: key })
      .then(function (result) {
        busy = false;
        if (result && result.action === "exit") {
          // The one and only path that may ask for the window to close.
          clearTransient();
          render.restore();
          return bridge.invoke("shutdown", {});
        }
        var screens = window.SatScreens;
        if (result && result.action === "deferred" && screens && screens.screenOf(key)) {
          // "Handed over" is not "done": the screen is where a handed-over command lands,
          // and it reads the application itself. If this launch has no screens behind it
          // the panel closes again and the deferred notice stays, which is the truth.
          return screens.open(key).then(function (view) {
            if (view === null) {
              show(outcome(result));
            } else {
              clearTransient();
              render.restore();
            }
            return result;
          });
        }
        show(outcome(result));
        return result;
      })
      .catch(function (error) {
        busy = false;
        var code = errorCode(error);
        if (code !== null) root.setAttribute("data-sat-error", code);
        show(failure(error));
      });
  }

  // --- boot -----------------------------------------------------------------

  function settle(state) {
    available = commandsOf(state);
    render.render(state, isAvailable);
    root.setAttribute("data-sat-commands", available.join(","));
    // The credential facts, as the application reported them, for a test (or a person
    // with a devtools window) to read without parsing a sentence.
    var credentials = (state && state.credentials) || {};
    root.setAttribute("data-sat-credential", String(credentials.state || "unknown"));
    root.setAttribute("data-sat-authentication", String(credentials.authentication || ""));
    root.setAttribute("data-sat-taxpayer", state && state.client ? "selected" : "none");
    if (state && state.persistence) root.setAttribute("data-sat-persistence", state.persistence);
    root.removeAttribute("data-sat-error");
  }

  function offline(error) {
    available = [];
    render.disconnected(isAvailable);
    var code = errorCode(error);
    if (code !== null) root.setAttribute("data-sat-error", code);
    root.setAttribute("data-sat-bridge", "unavailable");
    root.setAttribute("data-sat-credential", "unknown");
    root.removeAttribute("data-sat-authentication");
    root.removeAttribute("data-sat-taxpayer");
  }

  function load() {
    return bridge.invoke("get_app_state", {}).then(function (state) {
      settle(state);
      root.setAttribute("data-sat-bridge", "ready");
      return state;
    }, offline);
  }

  //: Read the state again, because something changed it. The same single path boot
  //: uses — no polling, no timer, and no way for the page to *compose* a header: the
  //: application is asked, and whatever it answers is drawn, including a refusal.
  function refresh() {
    if (bridge.mode === "none") return Promise.resolve(null);
    return load();
  }

  function boot() {
    root.setAttribute("data-sat-mode", bridge.mode);
    if (bridge.mode === "none") {
      // A static snapshot has no backend *by design*: not a failure, and it must not
      // paint anything over the design. The file:// snapshot stays pixel-identical.
      root.setAttribute("data-sat-bridge", "static");
      return;
    }
    // Between the first frame and the first answer nothing is known, so nothing is
    // claimed: the markup's happy-path literals are replaced before anyone can read
    // them as fact.
    available = [];
    render.checking(isAvailable);
    root.setAttribute("data-sat-bridge", "checking");
    bridge.ready.then(load, offline);
  }

  // --- wiring ---------------------------------------------------------------

  document.addEventListener("menu:activate", function (event) {
    var key = event.detail && event.detail.key;
    if (key) activate(key);
  });

  // Navigation is a person saying "I am looking elsewhere": whatever the last command
  // said is no longer the most useful thing on the line.
  document.addEventListener("menu:move", function () {
    clearTransient();
    render.restore();
  });

  // A screen acted, and the application's state may have changed with it: a contributor
  // onboarded, a configuration saved. The screen announces it; this module reads again
  // through the one path boot uses, so the header cannot drift from the application.
  document.addEventListener("sat:state-changed", function () {
    refresh();
  });

  window.__satMenu = { activate: activate, refresh: refresh };
  boot();
})();
