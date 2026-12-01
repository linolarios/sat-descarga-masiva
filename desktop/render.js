// M6-DESKTOP-P1.1 — the wire state, drawn. The only module that turns an application
// fact into something a person reads.
//
// Three rules keep it honest:
//
// - **The markup is the happy path.** Every value written here is byte-identical to the
//   literal `index.html` already carries, so a ready demo repaints the P0 design and the
//   pixel gate stays at zero. A write is skipped when it would not change the node.
// - **Doubt is drawn as doubt.** A state that cannot be read, a credential state that is
//   not one of the three, a client that is not an object: none of them may produce a
//   check mark or `SISTEMA LISTO`. The pessimistic branch is the default.
// - **No policy.** Which commands are available is the caller's answer (`available`);
//   this module only reflects it. It knows no menu key, no command and no bridge.
//
// `detail` is shown only where the port defines it as presentation-safe: the system
// line. The credential's own detail and the client's RFC are deliberately not drawn —
// the strip has no room for them and a status line is not an audit log.
(function () {
  "use strict";

  var NOTHING = "\u2014";
  var READY = "SISTEMA LISTO";
  var NOT_READY = "SISTEMA NO LISTO";
  var CHECKING = "VERIFICANDO SISTEMA";
  var DISCONNECTED = "SIN CONEXI\u00d3N";
  var NO_CLIENT = "SIN CLIENTE";

  //: `readiness` → what the strip shows. `unknown` is a dash on purpose: "we have not
  //: looked" is neither a check nor a cross, and a surface that guessed would lie.
  var CREDENTIALS = {
    ready: { value: "LISTA", check: "\u2713" },
    not_ready: { value: "NO LISTA", check: "\u2717" },
    unknown: { value: NOTHING, check: NOTHING }
  };

  var statusLine = document.querySelector(".status-label");
  var clientLine = document.querySelector(".client-value");
  var fielValue = document.querySelector("#fiel-value");
  var fielCheck = document.querySelector("#fiel-check");
  var rows = Array.prototype.slice.call(document.querySelectorAll("#menu .row"));

  //: The label a transient notice reverts to: the last *state-derived* one, never the
  //: string the markup happened to carry at load.
  var resting = null;

  function text(node, value) {
    if (node && node.textContent !== value) node.textContent = value;
  }

  function words(value) {
    return typeof value === "string" && value.trim() ? value.trim() : null;
  }

  function plain(value) {
    return Boolean(value) && typeof value === "object";
  }

  function credentialOf(state) {
    var credentials = plain(state) ? state.credentials : null;
    var readiness = plain(credentials) ? credentials.readiness : null;
    var known = Object.prototype.hasOwnProperty.call(CREDENTIALS, readiness);
    return known ? CREDENTIALS[readiness] : CREDENTIALS.unknown;
  }

  function clientOf(state) {
    var client = plain(state) ? state.client : null;
    if (!plain(client)) return NO_CLIENT;
    return words(client.name) || NO_CLIENT;
  }

  //: `ready` is the only truth here: a `detail` may explain a refusal, never turn one
  //: into a success, and an unreadable state is not evidence of readiness.
  function statusOf(state) {
    if (!plain(state)) return DISCONNECTED;
    if (state.ready !== true) return words(state.detail) || NOT_READY;
    return words(state.detail) || READY;
  }

  function paintCredentials(credential) {
    text(fielValue, credential.value);
    text(fielCheck, credential.check);
    if (fielValue) {
      fielValue.classList.toggle("is-not-ready", credential === CREDENTIALS.not_ready);
    }
  }

  function paintAvailability(available) {
    rows.forEach(function (row) {
      var key = row.getAttribute("data-key");
      var inert = !available(key);
      row.classList.toggle("is-unavailable", inert);
      row.setAttribute("aria-disabled", inert ? "true" : "false");
    });
  }

  function paint(label, client, credential, available) {
    resting = label;
    text(statusLine, label);
    text(clientLine, client);
    paintCredentials(credential);
    paintAvailability(available);
  }

  function anything() {
    return true;
  }

  function render(state, available) {
    paint(statusOf(state), clientOf(state), credentialOf(state), available || anything);
  }

  //: Nothing is known yet, and saying so is the point: a window must never show
  //: `SISTEMA LISTO` / `LISTA` for the moment before the first answer arrives.
  function checking(available) {
    paint(CHECKING, NOTHING, CREDENTIALS.unknown, available || anything);
  }

  //: The bridge never answered. Nothing on this surface is known to be true.
  function disconnected(available) {
    paint(DISCONNECTED, NO_CLIENT, CREDENTIALS.unknown, available || anything);
  }

  //: A transient message on the existing status line. The resting label is remembered
  //: separately, so `restore` needs no second copy of it.
  function notice(message) {
    text(statusLine, message);
  }

  function restore() {
    if (resting !== null) text(statusLine, resting);
  }

  window.SatRender = {
    render: render,
    checking: checking,
    disconnected: disconnected,
    notice: notice,
    restore: restore,
    restingText: function () {
      return resting;
    }
  };
})();
