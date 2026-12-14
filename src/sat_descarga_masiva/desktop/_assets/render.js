// M6-DESKTOP-P2 — the wire state, drawn. The only module that turns an application
// fact into something a person reads.
//
// Four rules keep it honest:
//
// - **The markup is the happy path.** A *verified* credential paints exactly the
//   literals `index.html` carries (`LISTA`, `✓`, `SISTEMA LISTO`), so the approved
//   design is repainted unchanged and the pixel gate stays meaningful.
// - **Doubt is drawn as doubt.** A state that cannot be read, a credential state that
//   is not one of the known ones, a client that is not an object: none of them may
//   produce a check mark or `SISTEMA LISTO`. The pessimistic branch is the default.
// - **Four facts, never one verdict.** The strip shows the *credential* (a certificate
//   in force, expired, absent) and the status line says what that means for the day's
//   work — including that SAT has not been asked yet. A certificate is not a session,
//   so a check mark means "SAT authenticated this" and nothing weaker.
// - **No policy.** Which commands are available is the caller's answer (`available`);
//   this module only reflects it. It knows no menu key, no command and no bridge.
//
// Copy is Spanish and lives here because copy is the presentation layer's business
// (§7b); the wire carries facts plus the short codes that name a reason.
(function () {
  "use strict";

  var NOTHING = "\u2014";
  var READY = "SISTEMA LISTO";
  var NOT_READY = "SISTEMA NO LISTO";
  var CHECKING = "VERIFICANDO SISTEMA";
  var DISCONNECTED = "SIN CONEXI\u00d3N";
  var NO_CLIENT = "SIN CONTRIBUYENTE";
  var DOWNLOAD_READY = "LISTO PARA DESCARGAR";
  var CHECK = "\u2713";

  //: `credentials.state` → what the FIEL field shows. `long` shrinks the type the way
  //: the design already does for a multi-word status (`.is-not-ready`), so a real state
  //: still fits the strip; `say` is the sentence the status line carries, and doubles as
  //: the field's tooltip.
  var CREDENTIALS = {
    not_configured: { value: "NO CONFIGURADA", long: true, say: "FIEL NO CONFIGURADA" },
    configured: { value: "VIGENTE", long: false, say: null },
    certificate_expired: { value: "VENCIDO", long: true, say: "CERTIFICADO VENCIDO" },
    certificate_not_yet_valid: {
      value: "NO VIGENTE",
      long: true,
      say: "CERTIFICADO A\u00daN NO VIGENTE"
    },
    certificate_unavailable: {
      value: "ILEGIBLE",
      long: true,
      say: "CERTIFICADO NO DISPONIBLE"
    },
    certificate_mismatch: {
      value: "OTRO RFC",
      long: true,
      say: "FIEL DE OTRO CONTRIBUYENTE"
    },
    access_error: { value: "SIN ACCESO", long: true, say: "FIEL NO DISPONIBLE" },
    unknown: { value: NOTHING, long: false, say: "ESTADO DE FIEL DESCONOCIDO" }
  };

  //: What a credential *in force* still does not say: whether SAT ever accepted it.
  var AUTHENTICATION = {
    verified: null,
    failed: "AUTENTICACI\u00d3N SAT RECHAZADA",
    not_attempted: "SIN VALIDAR AUTENTICACI\u00d3N SAT"
  };

  //: The provider's reason codes, in words. A code this build does not know is drawn as
  //: itself — never swallowed, and never turned into a healthy sentence.
  var REASONS = {
    no_taxpayer: "SIN CONTRIBUYENTE SELECCIONADO",
    ambiguous_taxpayer: "VARIOS CONTRIBUYENTES: ELIGE UNO",
    state_unavailable: "ESTADO NO DISPONIBLE",
    // The data folder is the first thing a fresh installation lacks, so its two answers are
    // the first two reasons a person will ever read here.
    // The first sentence a fresh installation shows, so it is a welcome and a next step
    // rather than a diagnosis: the folder is the one thing that is missing.
    no_root_chosen: "BIENVENIDO: ELIJA LA CARPETA DE SUS CLIENTES",
    root_unavailable: "LA CARPETA ELEGIDA YA NO EXISTE"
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

  function title(node, value) {
    if (!node) return;
    if (value === null) node.removeAttribute("title");
    else if (node.getAttribute("title") !== value) node.setAttribute("title", value);
  }

  function words(value) {
    return typeof value === "string" && value.trim() ? value.trim() : null;
  }

  function plain(value) {
    return Boolean(value) && typeof value === "object";
  }

  function known(table, key) {
    return Object.prototype.hasOwnProperty.call(table, key);
  }

  function credentialOf(state) {
    var credentials = plain(state) ? state.credentials : null;
    var name = plain(credentials) ? credentials.state : null;
    return known(CREDENTIALS, name) ? CREDENTIALS[name] : CREDENTIALS.unknown;
  }

  function authenticationOf(state) {
    var credentials = plain(state) ? state.credentials : null;
    var name = plain(credentials) ? credentials.authentication : null;
    return known(AUTHENTICATION, name) ? name : "not_attempted";
  }

  function reasonOf(value) {
    var code = words(value);
    if (code === null) return null;
    return known(REASONS, code) ? REASONS[code] : code;
  }

  //: The taxpayer: the registered name when the CSF gave one, the RFC when that is all
  //: the installation knows, and an explicit "nobody" when there is neither.
  function clientOf(state) {
    var client = plain(state) ? state.client : null;
    if (!plain(client)) return { text: NO_CLIENT, title: null };
    var name = words(client.name);
    var rfc = words(client.rfc);
    if (name && rfc) {
      return { text: name + " \u00b7 " + rfc, title: name + " \u2014 RFC " + rfc };
    }
    if (name) return { text: name, title: name + " \u2014 sin RFC configurado" };
    if (rfc) return { text: "RFC " + rfc, title: "nombre del contribuyente no disponible" };
    return { text: NO_CLIENT, title: null };
  }

  //: `detail` is the provider's reason, and it wins while it is present: a surface may
  //: explain a refusal but never turn one into a success. Otherwise the sentence is
  //: derived from the facts, in the order of what a person must fix first.
  function statusOf(state) {
    if (!plain(state)) return DISCONNECTED;
    if (state.ready !== true) return reasonOf(state.detail) || words(state.detail) || NOT_READY;
    var reason = reasonOf(state.detail);
    if (reason) return reason;

    var client = plain(state) ? state.client : null;
    if (!plain(client)) return REASONS.no_taxpayer;
    // The registered name comes from the CSF, which only *processing* needs: a client
    // with a valid FIEL can download without it, so a missing name is never "incomplete".
    var credential = credentialOf(state);
    if (credential.say) return credential.say;
    if (!words(client.name) && authenticationOf(state) !== "failed") return DOWNLOAD_READY;
    var authentication = authenticationOf(state);
    if (authentication === "verified") return READY;
    return AUTHENTICATION[authentication] || AUTHENTICATION.not_attempted;
  }

  function paintCredentials(state) {
    var credential = credentialOf(state);
    var verified =
      credential === CREDENTIALS.configured && authenticationOf(state) === "verified";
    text(fielValue, verified ? "LISTA" : credential.value);
    // A check mark is a claim about SAT, so it is drawn only when SAT answered: the
    // dash for "not looked at" and nothing at all for "looked at, and it is not that".
    text(fielCheck, verified ? CHECK : credential === CREDENTIALS.unknown ? NOTHING : "");
    title(fielValue, verified ? "AUTENTICACI\u00d3N SAT VERIFICADA" : credential.say);
    if (fielValue) fielValue.classList.toggle("is-not-ready", credential.long);
  }

  function paintAvailability(available) {
    rows.forEach(function (row) {
      var key = row.getAttribute("data-key");
      var inert = !available(key);
      row.classList.toggle("is-unavailable", inert);
      row.setAttribute("aria-disabled", inert ? "true" : "false");
    });
  }

  function paint(label, client, state, available) {
    resting = label;
    text(statusLine, label);
    text(clientLine, client.text);
    title(clientLine, client.title);
    paintCredentials(state);
    paintAvailability(available);
  }

  function anything() {
    return true;
  }

  //: Nothing is known, and nothing is claimed: the same shape the port uses for an
  //: unread state, so `checking` and `disconnected` need no second code path.
  var NOTHING_KNOWN = { credentials: { state: "unknown", authentication: "not_attempted" } };

  function render(state, available) {
    paint(statusOf(state), clientOf(state), state, available || anything);
  }

  //: Nothing is known yet, and saying so is the point: a window must never show
  //: `SISTEMA LISTO` / `LISTA` for the moment before the first answer arrives.
  function checking(available) {
    paint(CHECKING, { text: NOTHING, title: null }, NOTHING_KNOWN, available || anything);
  }

  //: The bridge never answered. Nothing on this surface is known to be true.
  function disconnected(available) {
    paint(DISCONNECTED, { text: NO_CLIENT, title: null }, NOTHING_KNOWN, available || anything);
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
