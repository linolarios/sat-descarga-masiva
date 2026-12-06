// M6-DESKTOP-UI (step 10) — the five screens, drawn from the application's own answers.
//
// One panel, five payloads. The module knows *nothing* about the engine: it asks the
// bridge for a screen (`screen_query`) and for the one action that screen ships
// (`screen_action`), then draws exactly what came back. Every number on this panel is a
// number the application reported — there is no fallback, no default count and no
// "probably fine", because a screen that invented one would be the one thing this
// milestone forbids.
//
// Four rules, and each of them is visible in the code below:
//
// - **The port's vocabulary, the page's words.** `available`, `detail`, `status`,
//   `outcome` and `reason` are codes. `COPY` turns a code into es-MX; a code this build
//   does not know is shown as-is rather than guessed at.
// - **An operation is watched, not assumed.** `run` answers "accepted", not "done", so
//   the panel polls `get_progress` until the operation stops running and then draws the
//   report. A run that fails is *drawn*, because the report is the explanation.
// - **Doubt is drawn as doubt.** An unknown status, a missing view, a code the build does
//   not ship: none of them may look like success. The pessimistic branch is the default.
// - **Nothing is held that the application did not say.** Closing a screen throws the
//   view away; reopening re-reads it. A cached panel would eventually disagree with the
//   run behind it.
(function () {
  "use strict";

  var bridge = window.SatBridge;
  var render = window.SatRender;

  //: How often a running operation is polled. A poll is a read, so its cost is a request.
  var POLL_MS = 250;

  //: The panel's own month table. It may not lean on `clock.js`: naming a month is a
  //: presentation of a period, and the clock owns the *instant* — two jobs, two tables.
  var MESES = ["ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC"];

  //: Menu key → screen name (the wire vocabulary of `application/ports/desktop_screens.py`).
  var SCREENS = { D: "download", P: "process", H: "history", V: "verify", C: "configure" };

  //: The one action each screen ships; history ships none (opening a record is a query).
  var ACTIONS = { download: "run", process: "run", verify: "run", configure: "save" };

  var TITLES = {
    download: "DESCARGAR DEL SAT",
    process: "PROCESAR PERIODO",
    history: "HISTORIAL DE PROCESOS",
    verify: "VERIFICAR SISTEMA",
    configure: "CONFIGURACIÓN"
  };

  //: Field labels for the configuration screen, and the reason codes a save can answer.
  var FIELD_NAMES = {
    carpeta_datos: "CARPETA DE DATOS",
    cliente: "CLIENTE",
    carpeta_descargas: "CARPETA DE DESCARGAS",
    regimen: "RÉGIMEN",
    // The credentials form: the FIEL this machine can prove it holds. Separate letters from
    // the settings above because it is not a setting — nothing here is written to
    // `configuracion.conf`, and the password in particular is written nowhere at all.
    credencial_rfc: "RFC DEL CONTRIBUYENTE",
    credencial_cer: "CERTIFICADO (.CER)",
    credencial_llave: "LLAVE PRIVADA (.KEY)",
    credencial_password: "CONTRASEÑA DE LA LLAVE"
  };
  var REASONS = {
    required: "OBLIGATORIO",
    too_long: "DEMASIADO LARGO",
    unknown_field: "CAMPO DESCONOCIDO",
    absolute_path: "USA SOLO UN NOMBRE DE CARPETA",
    traversal: "LA CARPETA NO PUEDE SALIR DE AQUI",
    separator: "SIN BARRAS: SOLO UN NOMBRE",
    no_values: "NO HAY NADA QUE GUARDAR",
    storage_unavailable: "NO SE PUDO ESCRIBIR",
    // `cliente` is a choice among this installation's client folders, so a value no
    // folder answers to is refused by name instead of being stored as a hope.
    unknown_client: "NO EXISTE ESE CONTRIBUYENTE",
    // The folder the window's picker returned cannot be the data folder: each refusal is a
    // different fix, so each gets its own words.
    read_only: "LO ELIGE LA APLICACIÓN",
    not_a_directory: "NO ES UNA CARPETA",
    too_broad: "ELIGE UNA CARPETA MÁS ESPECÍFICA",
    not_writable: "NO SE PUEDE ESCRIBIR AHÍ",
    // The credentials form's refusals: one `SetupProblem` each (§7), because each is a
    // different thing to go and fix.
    invalid_rfc: "NO ES UN RFC",
    missing_certificate: "FALTA EL CERTIFICADO",
    missing_private_key: "FALTA LA LLAVE PRIVADA",
    certificate_unreadable: "EL CERTIFICADO NO SE PUEDE LEER",
    private_key_unreadable: "LA LLAVE NO SE PUEDE LEER",
    missing_password: "FALTA LA CONTRASEÑA",
    invalid_password: "LA CONTRASEÑA NO ABRE LA LLAVE",
    private_key_mismatch: "LA LLAVE NO ES DE ESTE CERTIFICADO",
    certificate_expired: "EL CERTIFICADO ESTÁ VENCIDO",
    certificate_not_yet_valid: "EL CERTIFICADO AÚN NO ENTRA EN VIGOR",
    rfc_mismatch: "EL CERTIFICADO ES DE OTRO RFC",
    ambiguous_identity: "HAY DOS PARES DE CREDENCIALES",
    vault_unavailable: "NO HAY LLAVERO DEL SISTEMA: NO SE GUARDÓ NADA",
    credentials_not_installed: "NO SE PUDIERON INSTALAR: SE CONSERVÓ EL PAR ANTERIOR"
  };
  var STATUS = {
    idle: "EN ESPERA",
    running: "EN CURSO",
    completed: "COMPLETADA",
    empty: "SIN DOCUMENTOS",
    failed: "FALLO"
  };
  var LEVELS = { ready: "LISTO", degraded: "DEGRADADO", failed: "FALLIDO" };
  var OUTCOMES = { running: "EN CURSO", completed: "COMPLETADA", failed: "FALLO" };

  //: The verification screen's seven probes, in Spanish. Each code is one local question
  //: the provider actually asked (``composition/providers/desktop.py``); a code this
  //: build does not ship is shown as itself rather than guessed at.
  var CHECKS = {
    // The FIEL probe is *certificate* readiness: the `.cer`, its matching `.key`, this
    // client's RFC and the validity window — public data. It never opens the key, so the row
    // says "the certificate and key are here and in force", not "the password works"; that is
    // decided when a credential is installed and when a run resolves one
    // (`composition/downloader.py:certificate_ready`).
    identity: "IDENTIDAD FIEL",
    settings: "CONFIGURACIÓN",
    storage: "ALMACENAMIENTO",
    evidence: "EVIDENCIA",
    mapping: "CATÁLOGO DE CUENTAS",
    fiscal: "FISCAL"
  };

  //: The reason codes a *view* or a *report* can carry. One table because it is one
  //: vocabulary: `view.detail` explains why a screen will not run and `report.detail`
  //: explains how a run ended, and both are the provider's own short words — never a
  //: sentence it composed for this panel (§7b keeps the words here).
  var DETAILS = {
    operation_running: "OPERACIÓN EN CURSO",
    no_taxpayer: "SIN CONTRIBUYENTE SELECCIONADO",
    ambiguous_taxpayer: "ELIGE UN CONTRIBUYENTE EN CONFIGURACIÓN",
    state_unavailable: "NO SE PUDO LEER LA INSTALACIÓN",
    // The data folder: not chosen yet, or chosen and gone. Two answers, because one is fixed
    // by picking a folder and the other by finding where it went.
    no_root_chosen: "EMPECEMOS: ELIJA LA CARPETA DE SUS CLIENTES EN CONFIGURACIÓN",
    root_unavailable: "LA CARPETA ELEGIDA YA NO EXISTE",
    storage_unavailable: "NO SE PUDO ABRIR EL ALMACENAMIENTO",
    // Processing is offered only for a taxpayer with a chart, a constancia and evidence.
    mapping_unavailable: "FALTA EL CATÁLOGO DE CUENTAS DEL CONTRIBUYENTE",
    csf_unavailable: "FALTA LA CONSTANCIA DE SITUACIÓN FISCAL",
    no_evidence: "NO HAY EVIDENCIA DESCARGADA PARA ESTE CONTRIBUYENTE",
    // The folder picker's own three answers, plus the two ways a choice can land.
    directory_chosen: "CARPETA GUARDADA",
    directory_chosen_for_session: "CARPETA ELEGIDA PARA ESTA SESIÓN",
    directory_cancelled: "NO SE ELIGIÓ CARPETA",
    directory_unavailable: "ESTA VENTANA NO PUEDE ABRIR EL SELECTOR DE CARPETAS",
    // The file picker's answers, and the four ways an installation can land.
    file_chosen: "ARCHIVO ELEGIDO",
    file_cancelled: "NO SE ELIGIÓ ARCHIVO",
    file_unavailable: "ESTA VENTANA NO PUEDE ABRIR EL SELECTOR DE ARCHIVOS",
    credentials_installed: "CREDENCIALES INSTALADAS",
    credentials_unchanged: "LAS CREDENCIALES YA ESTABAN INSTALADAS",
    credentials_replaced: "CREDENCIALES REEMPLAZADAS",
    // Not a failure: the pair on disk is a different one, and a person has to say so before
    // it is overwritten. The panel draws the button that answers it.
    credentials_confirm_replace: "YA HAY OTRAS CREDENCIALES: CONFIRMA EL REEMPLAZO",
    saved_for_session: "GUARDADO PARA ESTA SESIÓN",
    identity_unavailable: "IDENTIDAD FIEL NO DISPONIBLE",
    credentials_rejected: "EL SAT RECHAZÓ LA CREDENCIAL",
    one_check_failed: "UNA COMPROBACIÓN FALLÓ",
    sat_timeout: "EL SAT NO RESPONDIÓ A TIEMPO",
    sat_request_failed: "LA SOLICITUD AL SAT FALLÓ",
    unexpected_sat_response: "RESPUESTA DEL SAT INESPERADA",
    operation_failed: "ERROR AL PROCESAR",
    // An unexpected exception: a defect, recorded with its traceback rather than classified
    // as a SAT verdict (Q-E). It carries no detail because the detail is a traceback.
    internal_error: "ERROR INTERNO",
    // §7's error classifications, which a download report carries as its outcome.
    ok: "COMPLETADA",
    retry: "REINTENTO",
    partition: "PARTICIÓN",
    quota_wait: "ESPERA DE CUOTA",
    duplicate: "DUPLICADO",
    not_found: "SIN DOCUMENTOS",
    authentication: "CREDENCIALES RECHAZADAS",
    fatal: "ERROR FATAL",
    unknown: "ESTADO DESCONOCIDO"
  };

  //: §7's pipeline stages and §9's DIOT conclusions: the identifiers the use cases name,
  //: in the words a person reads.
  var STAGES = {
    onboarding: "REGISTRO",
    ingestion: "INGESTA",
    fiscal: "FISCAL",
    accounting: "CONTABILIDAD",
    export: "EXPORTACIÓN",
    diot: "DIOT"
  };
  var MESSAGES = {
    file_written: "ARCHIVO GENERADO",
    no_operations: "SIN OPERACIONES",
    not_obligated: "NO OBLIGADO",
    obligation_undetermined: "OBLIGACIÓN NO DETERMINADA",
    refused: "RECHAZADO"
  };

  //: A stage's counters, named. The keys are the use cases' own (`parsed`, `packages`,
  //: `postings`); the label is the panel's.
  var COUNTS = {
    packages: "PAQUETES",
    artifacts: "ARCHIVOS",
    parsed: "PROCESADOS",
    quarantined: "EN CUARENTENA",
    failed: "CON ERROR",
    conflicted: "EN CONFLICTO",
    posted: "CONTABILIZADOS",
    proposed: "PROPUESTOS",
    skipped: "OMITIDOS",
    refused: "RECHAZADOS",
    postings: "ASIENTOS",
    sheets: "HOJAS",
    rows: "FILAS",
    findings: "HALLAZGOS",
    files: "ARCHIVOS"
  };

  //: The four transport codes (`contract.py`), in words. A code is a diagnostic, so an
  //: unknown one is shown as itself — never swallowed, never dressed as a success.
  var ERRORS = {
    UNKNOWN_METHOD: "MÉTODO NO DISPONIBLE",
    INVALID_PARAMS: "PARÁMETROS INVÁLIDOS",
    OPERATION_FAILED: "ERROR AL PROCESAR",
    BRIDGE_CLOSED: "COMUNICACIÓN CERRADA"
  };

  //: §7b's three unmeasurable waits (`Activity`), as the progress line names them.
  var ACTIVITIES = {
    "checking-credentials": "REVISANDO CREDENCIALES",
    "submitting-request": "ENVIANDO SOLICITUD",
    polling: "CONSULTANDO AL SAT"
  };

  var COPY = {
    loading: "CONSULTANDO...",
    choosing: "ABRIENDO EL SELECTOR DE CARPETAS...",
    picking: "ABRIENDO EL SELECTOR DE ARCHIVOS...",
    installing: "INSTALANDO CREDENCIALES...",
    install: "INSTALAR CREDENCIALES",
    credentials: "CREDENCIALES DEL SAT",
    confirmReplace: "YA HAY OTRAS CREDENCIALES INSTALADAS PARA ESTE RFC",
    replace: "REEMPLAZAR CREDENCIALES",
    show: "VER",
    hide: "OCULTAR",
    refused: "NO DISPONIBLE",
    running: "OPERACIÓN EN CURSO",
    noPeriods: "SIN PERIODOS",
    unselected: "SIN SELECCIONAR",
    noRuns: "SIN EJECUCIONES EN ESTA SESIÓN",
    noChecks: "SIN COMPROBACIONES",
    downloads: "PAQUETES",
    documents: "DOCUMENTOS",
    generatedNow: "GENERADO EN ESTA EJECUCIÓN",
    generatedBefore: "DE UNA EJECUCIÓN ANTERIOR",
    missingFile: "ARCHIVO YA NO ESTÁ",
    nothing: "\u2014"
  };

  //: The configuration screen's confirmation, by what the store actually did — `saved`
  //: only when a file holds the value, `saved_for_session` when the window is all that does.
  var SAVED = {
    saved: "GUARDADO",
    saved_for_session: "GUARDADO PARA ESTA SESIÓN"
  };

  //: The two report kinds M4/M5 name, as the history detail labels them.
  var EXPORT_KINDS = { xlsx: "EXCEL", diot: "DIOT" };

  var panel = document.getElementById("screen");
  var titleNode = document.getElementById("screen-title");
  var hintNode = document.getElementById("screen-hint");
  var bodyNode = document.getElementById("screen-body");
  var footNode = document.getElementById("screen-foot");
  var surface = document.getElementById("design-surface");
  //: The one keycap whose promise changes with the layer: `Enter` selects at the menu
  //: and runs inside a screen. `Esc` and the arrows read the same everywhere.
  var actCap = document.querySelector(".cap-label.l2");

  //: The open screen, or `null`. Everything the panel draws is read from here.
  var current = null;
  var timer = null; //: the poll that is waiting
  var sequence = 0; //: invalidates a poll armed for a screen that has since closed

  // --- small DOM helpers ----------------------------------------------------

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function line(tag, name, value, selected) {
    var row = el("div", "screen-line" + (selected ? " is-selected" : ""));
    row.appendChild(el("span", "tag", tag || ""));
    row.appendChild(el("span", "name", name));
    row.appendChild(el("span", "value", value));
    return row;
  }

  function note(text) {
    return el("div", "screen-note", text);
  }

  function rule() {
    return el("div", "screen-rule");
  }

  function pad2(value) {
    return value < 10 ? "0" + value : String(value);
  }

  //: `{year, month}` as the panel writes it. A period this build cannot name is refused
  //: rather than printed as `undefined`.
  function periodText(period) {
    if (!period || typeof period.year !== "number" || typeof period.month !== "number") {
      return COPY.nothing;
    }
    var month = MESES[period.month - 1];
    return (month || COPY.nothing) + " " + period.year;
  }

  function countText(value) {
    return typeof value === "number" ? String(value) : COPY.nothing;
  }

  function statusText(code) {
    return Object.prototype.hasOwnProperty.call(STATUS, code) ? STATUS[code] : COPY.nothing;
  }

  function outcomeText(code) {
    return Object.prototype.hasOwnProperty.call(OUTCOMES, code) ? OUTCOMES[code] : COPY.nothing;
  }

  function levelText(code) {
    return Object.prototype.hasOwnProperty.call(LEVELS, code) ? LEVELS[code] : COPY.nothing;
  }

  function reasonText(code) {
    return Object.prototype.hasOwnProperty.call(REASONS, code) ? REASONS[code] : String(code);
  }

  function fieldName(code) {
    return Object.prototype.hasOwnProperty.call(FIELD_NAMES, code) ? FIELD_NAMES[code] : String(code).toUpperCase();
  }

  //: A code from a closed table. The fallbacks differ on purpose: a stage or a check is a
  //: *label* the panel must show, so an unknown one is written as itself; a reason or a
  //: sentence is something the panel may not invent, so an unknown one yields `null` and
  //: the caller falls back to its own Spanish wording.
  function codeText(table, code) {
    return Object.prototype.hasOwnProperty.call(table, code) ? table[code] : null;
  }

  function checkText(code) {
    if (codeText(CHECKS, code) !== null) return CHECKS[code];
    // `{probe}_unavailable` is the provider's own shape for a failed probe.
    var suffix = "_unavailable";
    if (typeof code === "string" && code.length > suffix.length &&
        code.slice(-suffix.length) === suffix) {
      var name = codeText(CHECKS, code.slice(0, -suffix.length));
      if (name !== null) return name + " NO DISPONIBLE";
    }
    return String(code).toUpperCase();
  }

  function detailText(code) {
    return typeof code === "string" ? codeText(DETAILS, code) : null;
  }

  function stageText(code) {
    var name = codeText(STAGES, code);
    return name !== null ? name : String(code).toUpperCase();
  }

  function messageText(code) {
    return typeof code === "string" ? codeText(MESSAGES, code) : null;
  }

  function activityText(code) {
    var name = codeText(ACTIVITIES, code);
    return name !== null ? name : String(code).toUpperCase();
  }

  //: What the store did with a save, in words: the detail the provider answered with, or
  //: the session wording when a build answers nothing this table knows.
  function savedText(code) {
    var name = codeText(SAVED, code);
    return name !== null ? name : SAVED.saved_for_session;
  }

  //: A record's taxpayer and instants. A field the provider did not send reads as the dash,
  //: never as `undefined`: an older record is a record without that fact, not a broken one.
  function rfcText(record) {
    return record && record.client_rfc ? String(record.client_rfc) : COPY.nothing;
  }

  function whenText(value) {
    if (!value) return COPY.nothing;
    var text = String(value).replace("T", " ");
    return text.length >= 16 ? text.slice(0, 16) : text;
  }

  //: One report: what it is, which file, and whether this run wrote it — and whether the
  //: file is still there. The three answers are different facts and are never collapsed.
  function exportText(entry) {
    var kind = EXPORT_KINDS[entry.kind] || String(entry.kind || "").toUpperCase();
    var state;
    if (entry.present !== true) state = COPY.missingFile;
    else if (entry.generated_by_this_run === true) state = COPY.generatedNow;
    else state = COPY.generatedBefore;
    return kind + " · " + String(entry.file_name || COPY.nothing) + " · " + state;
  }

  function countLabel(code) {
    var name = codeText(COUNTS, code);
    return name !== null ? name : String(code).toUpperCase();
  }

  function errorText(code) {
    var name = codeText(ERRORS, code);
    return name !== null ? name : String(code);
  }

  //: The panel's own state, in the DOM: what the specs and the pixel probes read.
  function publish(state) {
    if (!panel) return;
    panel.setAttribute("data-screen", current ? current.screen : "");
    panel.setAttribute("data-screen-state", state || "");
  }

  // --- opening and closing --------------------------------------------------

  function paintCaps(opened) {
    // The footer keycaps promise what the keys do: inside a screen `Enter` runs the
    // screen's one action, at the menu it selects. `Esc` keeps its single word — it
    // dismisses the topmost layer, here and everywhere — so it is not repainted.
    if (actCap) actCap.textContent = opened ? "Ejecutar" : "Seleccionar";
  }

  function stopPolling() {
    sequence += 1;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  }

  function show(name) {
    stopPolling();
    current = {
      screen: name,
      view: null,
      index: 0,
      period: null,
      detail: null,
      errors: [],
      // The credentials form's two extra facts: what the last action said, and whether the
      // provider is waiting for a person to confirm replacing a different pair.
      confirmReplace: false,
      running: false,
      activity: null,
      completed: null,
      total: null,
      report: null
    };
    if (panel) {
      panel.classList.add("is-open");
      panel.setAttribute("aria-hidden", "false");
    }
    if (titleNode) titleNode.textContent = TITLES[name] || "";
    if (hintNode) hintNode.textContent = "";
    if (bodyNode) {
      clear(bodyNode);
      bodyNode.appendChild(note(COPY.loading));
    }
    if (footNode) footNode.textContent = "";
    paintCaps(true);
    publish("loading");
    return query();
  }

  function close() {
    stopPolling();
    current = null;
    if (panel) {
      panel.classList.remove("is-open");
      panel.setAttribute("aria-hidden", "true");
    }
    [bodyNode, titleNode, hintNode, footNode].forEach(function (node) {
      if (node) clear(node);
    });
    paintCaps(false);
    publish("");
    if (surface && typeof surface.focus === "function") surface.focus();
    return true;
  }

  function isOpen() {
    return current !== null;
  }

  // --- reading --------------------------------------------------------------

  function query() {
    if (!current) return Promise.resolve(null);
    var screen = current.screen;
    var params = { screen: screen };
    var record = current.detail;
    if (screen === "history" && record) params.record = record;
    if (current.period && ACTIONS[screen]) params.period = current.period;
    return bridge.invoke("screen_query", params).then(
      function (view) {
        if (!current || current.screen !== screen) return null;
        current.view = view;
        draw("ready");
        return view;
      },
      function (error) {
        failed(error, "query");
        return null;
      }
    );
  }

  function failed(error, phase) {
    var code = (error && error.code) || "OPERATION_FAILED";
    if (phase === "query" && code === "UNKNOWN_METHOD") {
      // This launch has no screens behind it (a static snapshot, or a test double that
      // only answers the app state). Back to the menu and say so once, rather than
      // leaving an empty panel that looks like an empty answer.
      close();
      if (render) render.notice(COPY.refused);
      return;
    }
    if (!current) return;
    current.view = null;
    current.running = false;
    stopPolling();
    draw("error", code);
  }

  function draw(state, code) {
    if (!current || !bodyNode) return;
    clear(bodyNode);
    if (state === "error") {
      bodyNode.appendChild(note("ERROR: " + errorText(code)));
      if (footNode) footNode.textContent = "ESC · VOLVER";
      publish("error");
      return;
    }
    var view = current.view || {};
    if (current.screen === "download" || current.screen === "process") drawPeriods(view);
    else if (current.screen === "history") drawHistory(view);
    else if (current.screen === "verify") drawVerify(view);
    else drawForm(view);
    publish(state);
  }

  // --- the period screens (download / process) ------------------------------

  function drawPeriods(view) {
    var periods = Array.isArray(view.periods) ? view.periods : [];
    if (!periods.length) bodyNode.appendChild(note(COPY.noPeriods));
    periods.forEach(function (period, index) {
      var selected = index === current.index;
      var row = line("[" + (index + 1) + "]", periodText(period), selected ? "\u25B6" : "", selected);
      row.setAttribute("data-period", String(index));
      row.setAttribute("data-selected", selected ? "true" : "false");
      row.addEventListener("click", function () {
        choose(index);
      });
      bodyNode.appendChild(row);
    });
    if (!current.period && periods.length) current.period = periods[current.index] || periods[0];
    bodyNode.appendChild(rule());
    if (view.available !== true) {
      // The provider's own answer: an unavailable screen is not a hidden one. Its reason
      // is a code, so the sentence is the panel's — and a code this build does not know
      // says "no disponible" rather than echoing an identifier at a person.
      var why = detailText(view.detail);
      bodyNode.appendChild(note(why === null ? COPY.refused : COPY.refused + ": " + why));
    }
    drawOperation();
  }

  function drawOperation() {
    if (!bodyNode) return;
    if (current.running) {
      bodyNode.appendChild(line("", "ESTADO", COPY.running));
      if (current.activity) bodyNode.appendChild(line("", "ACTIVIDAD", activityText(current.activity)));
      if (typeof current.completed === "number" && typeof current.total === "number") {
        bodyNode.appendChild(line("", "AVANCE", current.completed + " DE " + current.total));
      }
      if (footNode) footNode.textContent = "ESPERANDO AL MOTOR";
      return;
    }
    var report = current.report;
    if (!report) {
      bodyNode.appendChild(line("", "ESTADO", STATUS.idle));
      if (footNode) footNode.textContent = "ENTER · EJECUTAR    ESC · VOLVER";
      return;
    }
    var state = report.status
      ? statusText(report.status)
      : report.accepted
        ? "TERMINADA"
        : STATUS.failed;
    bodyNode.appendChild(line("", "ESTADO", state));
    if (current.screen === "download") {
      bodyNode.appendChild(line("", COPY.downloads, countText(report.packages)));
    } else {
      bodyNode.appendChild(line("", COPY.documents, countText(report.documents)));
    }
    if (report.failed_stage) {
      bodyNode.appendChild(line("", "ETAPA FALLIDA", stageText(report.failed_stage)));
    }
    if (Array.isArray(report.stages) && report.stages.length) {
      bodyNode.appendChild(rule());
      report.stages.forEach(function (stage) {
        bodyNode.appendChild(line("", stageText(stage.stage), countsText(stage.counts)));
        var said = messageText(stage.message);
        if (said !== null) bodyNode.appendChild(note(said));
      });
    }
    if (Array.isArray(report.outputs) && report.outputs.length) {
      bodyNode.appendChild(rule());
      report.outputs.forEach(function (name) {
        bodyNode.appendChild(line("", "ARCHIVO", String(name)));
      });
    }
    var detail = detailText(report.detail);
    if (detail !== null) bodyNode.appendChild(note(detail));
    if (footNode) footNode.textContent = "ENTER · EJECUTAR    ESC · VOLVER";
  }

  //: A stage's counters, in the order the stage wrote them: `PAQUETES=1  ARCHIVOS=2`.
  function countsText(counts) {
    if (!counts || typeof counts !== "object") return COPY.nothing;
    return Object.keys(counts)
      .map(function (key) {
        return countLabel(key) + "=" + counts[key];
      })
      .join("  ");
  }

  // --- process history ------------------------------------------------------

  function drawHistory(view) {
    var records = Array.isArray(view.records) ? view.records : [];
    if (current.detail) {
      drawRecord(view.record || null);
      return;
    }
    if (!records.length) {
      // Two different emptinesses: a taxpayer with no runs yet, and a launch with no
      // taxpayer to list for. The provider's code says which; the panel owns the words, and
      // a code this build does not know falls back to the plain sentence.
      bodyNode.appendChild(note(detailText(view.detail) || COPY.noRuns));
    }
    records.forEach(function (record, index) {
      var selected = index === current.index;
      var row = line(
        "[" + (index + 1) + "]",
        rfcText(record) + " · " + periodText(record.period),
        outcomeText(record.outcome) + " · " + countText(record.documents) + " " + COPY.documents,
        selected
      );
      row.setAttribute("data-run", String(record.run_id));
      row.setAttribute("data-selected", selected ? "true" : "false");
      row.addEventListener("click", function () {
        choose(index);
        openRecord();
      });
      bodyNode.appendChild(row);
    });
    bodyNode.appendChild(rule());
    bodyNode.appendChild(note("HISTORIAL DE PROCESOS"));
    if (footNode) footNode.textContent = "ENTER · ABRIR    ESC · VOLVER";
  }

  function drawRecord(record) {
    if (!record) {
      bodyNode.appendChild(note(COPY.noRuns));
      return;
    }
    bodyNode.appendChild(line("", "PROCESO", String(record.run_id)));
    bodyNode.appendChild(line("", "CONTRIBUYENTE", rfcText(record)));
    bodyNode.appendChild(line("", "PERIODO", periodText(record.period)));
    bodyNode.appendChild(line("", "ESTADO", outcomeText(record.outcome)));
    bodyNode.appendChild(line("", "INICIO", whenText(record.started_at)));
    bodyNode.appendChild(line("", "FIN", whenText(record.finished_at)));
    bodyNode.appendChild(line("", COPY.documents, countText(record.documents)));
    bodyNode.appendChild(line("", COPY.downloads, countText(record.packages)));
    // The reports the period has, and whether this run is the one that wrote them. A run
    // that only inherited a file lists it as such rather than claiming the work.
    var exports = Array.isArray(record.exports) ? record.exports : [];
    if (exports.length) {
      bodyNode.appendChild(rule());
      bodyNode.appendChild(note("ARCHIVOS DEL PERIODO"));
      exports.forEach(function (entry) {
        bodyNode.appendChild(note(exportText(entry)));
      });
    }
    var why = detailText(record.detail);
    if (why !== null) bodyNode.appendChild(note(why));
    if (footNode) footNode.textContent = "ESC · VOLVER A LA LISTA";
  }

  // --- verification ---------------------------------------------------------

  function drawVerify(view) {
    var checks = Array.isArray(view.checks) ? view.checks : [];
    bodyNode.appendChild(line("", "NIVEL", levelText(view.level)));
    bodyNode.appendChild(rule());
    if (!checks.length) bodyNode.appendChild(note(COPY.noChecks));
    checks.forEach(function (check) {
      var row = line(
        check.ok ? "\u2713" : "\u2717",
        checkText(check.check),
        check.ok ? "OK" : checkDetail(check)
      );
      row.setAttribute("data-check", String(check.check));
      row.setAttribute("data-ok", check.ok ? "true" : "false");
      if (!check.ok) row.classList.add("is-quiet");
      bodyNode.appendChild(row);
    });
    var why = detailText(view.detail);
    if (why !== null) bodyNode.appendChild(note(why));
    if (footNode) footNode.textContent = "ENTER · REVISAR DE NUEVO    ESC · VOLVER";
  }

  //: What a failed probe's own detail says, in Spanish; a probe that gave no reason gets
  //: the panel's word rather than an empty cell.
  function checkDetail(check) {
    // A failed probe carries `{probe}_unavailable`. The panel's own table wins when it names
    // the code (so a row can say "IDENTIDAD FIEL NO DISPONIBLE" rather than a generic suffix),
    // and the probe's label is the fallback for a code this build does not ship.
    if (typeof check.detail === "string" && check.detail) {
      var said = detailText(check.detail);
      return said !== null ? said : checkText(check.detail);
    }
    return STATUS.failed;
  }

  // --- configuration --------------------------------------------------------

  //: One editable value. A field that offers `options` is a *choice* — the taxpayers this
  //: installation holds — so it is drawn as a dropdown of exactly those names: `cliente`
  //: names a client folder (§7), and a typed name no folder answers to is a refusal waiting
  //: to happen. Every other field stays a text box, except the two special cases below:
  //: `secret` draws a masked input with a show/hide control (a password is typed here and
  //: never read back), and an `action` field is filled by the window's own picker.
  //:
  //: The page owns all three drawings; the provider only says which field is which.
  function fieldElement(field) {
    var options = Array.isArray(field.options) ? field.options : [];
    if (!options.length) {
      var input = el("input", "screen-input");
      input.type = field.secret === true ? "password" : "text";
      // A read-only field is *reported*, not offered: the folder is chosen with the window's
      // own picker and the régimen comes from the constancia. Drawing it as an editable box
      // would invite a value the application refuses (§B5).
      if (field.read_only === true) {
        input.readOnly = true;
        input.classList.add("is-readonly");
      }
      if (field.secret === true) {
        input.setAttribute("autocomplete", "new-password");
        input.setAttribute("spellcheck", "false");
      }
      return input;
    }
    var select = el("select", "screen-input");
    var unselected = el("option", null, COPY.unselected);
    unselected.value = "";
    select.appendChild(unselected);
    options.forEach(function (option) {
      var node = el("option", null, option);
      node.value = option;
      select.appendChild(node);
    });
    return select;
  }

  //: The show/hide control beside a masked field. Presentation only: it flips the input's
  //: `type`, which is the browser's own masking, and it never reads the value.
  function secretToggle(input) {
    var button = el("button", "screen-button", COPY.show);
    button.type = "button";
    button.setAttribute("data-secret-toggle", "true");
    button.addEventListener("click", function (event) {
      event.preventDefault();
      var hidden = input.type === "password";
      input.type = hidden ? "text" : "password";
      button.textContent = hidden ? COPY.hide : COPY.show;
    });
    return button;
  }

  //: A picker's trigger: one action, no value, and it works for all three of them (the data
  //: folder and the two FIEL files) because the provider names the action on the field.
  function pickButton(field) {
    var button = el("button", "screen-button", pickLabel(field.action));
    button.type = "button";
    button.setAttribute("data-pick", field.action);
    button.addEventListener("click", function (event) {
      event.preventDefault();
      pick(field.action);
    });
    return button;
  }

  function pickLabel(action) {
    if (action === "certificate") return "ELEGIR .CER";
    if (action === "private_key") return "ELEGIR .KEY";
    return "ELEGIR CARPETA";
  }

  //: Ask the window for a path. The folder and the two files are the same round trip: an
  //: action, no value, and a view that comes back with the *name* the picker answered.
  function pick(action) {
    if (!current || current.running) return Promise.resolve(null);
    if (render) render.notice(action === "folder" ? COPY.choosing : COPY.picking);
    var params = { screen: "configure", action: action === "folder" ? "choose" : "pick" };
    // The picks are told apart by a value, because they are one action to the provider.
    if (action !== "folder") params.values = { file: action, credencial_rfc: draftOf("credencial_rfc") };
    return bridge.invoke("screen_action", params).then(
      function (outcome) {
        settle(outcome);
        if (outcome && outcome.accepted === true) {
          document.dispatchEvent(new CustomEvent("sat:state-changed"));
        }
        return outcome;
      },
      function (error) {
        failed(error, "action");
        return null;
      }
    );
  }

  //: The install button: it submits the credentials group, never the settings one.
  function installButton() {
    var button = el("button", "screen-button", COPY.install);
    button.type = "button";
    button.setAttribute("data-credentials-install", "true");
    button.addEventListener("click", function (event) {
      event.preventDefault();
      install(false);
    });
    return button;
  }

  //: Run the credential installation. `confirm` is the person's answer to "there are other
  //: credentials installed; replace them?", which the provider asks for and never assumes.
  function install(confirm) {
    if (!current || current.running) return Promise.resolve(null);
    if (render) render.notice(COPY.installing);
    var values = { credencial_rfc: draftOf("credencial_rfc"), credencial_password: draftOf("credencial_password") };
    if (confirm) values.confirm = "1";
    return bridge.invoke("screen_action", { screen: "configure", action: "install", values: values }).then(
      function (outcome) {
        settle(outcome);
        if (outcome && outcome.accepted === true) {
          document.dispatchEvent(new CustomEvent("sat:state-changed"));
        }
        return outcome;
      },
      function (error) {
        failed(error, "action");
        return null;
      }
    );
  }

  //: One field's current text: what the person typed, falling back to what the screen showed.
  function draftOf(field) {
    if (current && current.draft && current.draft[field] !== undefined) {
      return current.draft[field];
    }
    var fields = (current && current.view && current.view.fields) || [];
    for (var i = 0; i < fields.length; i += 1) {
      if (fields[i].field === field) return fields[i].value;
    }
    return "";
  }

  function drawForm(view) {
    var fields = Array.isArray(view.fields) ? view.fields : [];
    if (!current.draft) current.draft = {};
    if (!fields.length) bodyNode.appendChild(note("SIN CAMPOS"));
    var group = null;
    fields.forEach(function (field, index) {
      if (field.group && field.group !== group) {
        // The panel carries two forms: the stored settings and the FIEL installation. They are
        // told apart by the provider's own `group`, never by the page reading field names.
        group = field.group;
        if (group !== "configuracion") {
          bodyNode.appendChild(rule());
          bodyNode.appendChild(note(groupTitle(group)));
        }
      }
      var row = el("div", "screen-form-row");
      row.appendChild(el("span", "name", fieldName(field.field)));
      var input = fieldElement(field);
      input.setAttribute("data-field", field.field);
      input.setAttribute("aria-label", fieldName(field.field));
      input.value =
        current.draft[field.field] === undefined ? field.value : current.draft[field.field];
      input.addEventListener("focus", function () {
        current.index = index;
        paintFocus();
      });
      var remember = function () {
        current.draft[field.field] = input.value;
        current.saved = false;
        current.errors = [];
      };
      input.addEventListener("input", remember);
      // A dropdown answers with `change` as well as `input`; a text box only with the
      // latter. Listening to both keeps one handler for both kinds of field.
      input.addEventListener("change", remember);
      input.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          // One keypress, one layer: the field consumes the key so the menu above it
          // never reads the same `Esc` as its own (app.js drops a handled keypress).
          if (event.repeat) {
            event.preventDefault();
            return;
          }
          back();
          event.preventDefault();
          event.stopPropagation();
          return;
        }
        if (input.tagName === "SELECT" && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
          // A dropdown moves through its own options with the arrows; the form's focus ring
          // would otherwise swallow the key and the choice could not be changed.
          return;
        }
        var handled = formKey(event.key);
        if (handled) event.preventDefault();
      });
      row.appendChild(input);
      if (field.secret === true) row.appendChild(secretToggle(input));
      // A value the window must supply has one way in: its own picker. The path it returns is
      // the application's to keep — this button never shows or accepts one (§B5).
      if (field.action) row.appendChild(pickButton(field));
      bodyNode.appendChild(row);

      var error = errorFor(field.field);
      if (error) bodyNode.appendChild(note(fieldName(field.field) + ": " + error));
    });
    bodyNode.appendChild(rule());
    var formError = errorFor(null);
    if (formError) bodyNode.appendChild(note(formError));
    // The pair is on disk and a different one was submitted: a person has to say so, and this
    // is the button that says it. Drawn only when the provider asked (never assumed).
    if (current.confirmReplace) {
      bodyNode.appendChild(note(COPY.confirmReplace));
      bodyNode.appendChild(confirmButton());
    }
    if (current.detail === "credentials_installed" ||
        current.detail === "credentials_unchanged" ||
        current.detail === "credentials_replaced") {
      bodyNode.appendChild(note(detailText(current.detail)));
    }
    if (current.saved) bodyNode.appendChild(note(savedText(current.savedDetail)));
    bodyNode.appendChild(installButton());
    if (footNode) footNode.textContent = "TAB · CAMPO    ENTER · GUARDAR    ESC · VOLVER";
    paintFocus();
    focusField(current.index);
  }

  //: One heading per form, in the panel's own words.
  function groupTitle(group) {
    return group === "credenciales" ? COPY.credentials : "CONFIGURACIÓN";
  }

  //: The answer to "replace the pair that is already installed?".
  function confirmButton() {
    var button = el("button", "screen-button", COPY.replace);
    button.type = "button";
    button.setAttribute("data-credentials-confirm", "true");
    button.addEventListener("click", function (event) {
      event.preventDefault();
      install(true);
    });
    return button;
  }

  //: The reason a field was refused, or the form-level one when `field` is `null`.
  function errorFor(field) {
    var errors = current.errors || [];
    for (var i = 0; i < errors.length; i += 1) {
      var name = errors[i].field;
      if (field === null ? name === "configuracion" : name === field) {
        return reasonText(errors[i].reason);
      }
    }
    return null;
  }

  function paintFocus() {
    if (!bodyNode) return;
    var inputs = bodyNode.querySelectorAll(".screen-input");
    for (var i = 0; i < inputs.length; i += 1) {
      inputs[i].classList.toggle("is-focused", i === current.index);
    }
  }

  function focusField(index) {
    if (!bodyNode) return;
    var inputs = bodyNode.querySelectorAll(".screen-input");
    if (!inputs.length) return;
    current.index = (index + inputs.length) % inputs.length;
    paintFocus();
    inputs[current.index].focus();
  }

  //: The submitted form: what the person typed, falling back to what the screen showed.
  //: Read-only fields are never submitted — the application owns those values (the folder and
  //: the two FIEL files are the pickers' answers, the régimen is the constancia's), and a
  //: submission that echoed them back would be a page claiming a value it cannot set.
  //: Only the ``configuracion`` group is a settings save: the credentials form has its own
  //: button and its own action, so a save can never install a FIEL.
  function submitted() {
    var values = {};
    var fields = (current.view && current.view.fields) || [];
    fields.forEach(function (field) {
      if (field.read_only === true) return;
      if (field.group && field.group !== "configuracion") return;
      values[field.field] =
        current.draft && current.draft[field.field] !== undefined
          ? current.draft[field.field]
          : field.value;
    });
    return values;
  }

  function formKey(name) {
    if (!current) return false;
    if (name === "Enter") {
      run();
      return true;
    }
    if (name === "ArrowDown") {
      focusField(current.index + 1);
      return true;
    }
    if (name === "ArrowUp") {
      focusField(current.index - 1);
      return true;
    }
    if (name === "Tab") {
      focusField(current.index + 1);
      return true;
    }
    return false;
  }

  // --- acting ---------------------------------------------------------------

  function run() {
    if (!current) return Promise.resolve(null);
    var screen = current.screen;
    var action = ACTIONS[screen];
    if (!action) return Promise.resolve(null);
    if (current.running) {
      if (render) render.notice(COPY.running);
      return Promise.resolve(null);
    }
    var params = { screen: screen, action: action };
    if (current.period) params.period = current.period;
    if (screen === "configure") params.values = submitted();
    if (footNode && (screen === "download" || screen === "process")) {
      footNode.textContent = "ESPERANDO AL MOTOR";
    }
    return bridge.invoke("screen_action", params).then(
      function (outcome) {
        if (!current || current.screen !== screen) return null;
        settle(outcome);
        // Whatever the screen just did may have changed the application's state (a
        // contributor onboarded, a configuration saved), so the header is told to read
        // again. Only an *accepted* action changed anything; a refusal did not.
        if (outcome && outcome.accepted === true) {
          document.dispatchEvent(new CustomEvent("sat:state-changed"));
        }
        return outcome;
      },
      function (error) {
        failed(error, "action");
        return null;
      }
    );
  }

  function settle(outcome) {
    if (!outcome || typeof outcome !== "object") {
      failed({ code: "OPERATION_FAILED" }, "action");
      return;
    }
    if (current.screen === "configure") {
      current.errors = Array.isArray(outcome.errors) ? outcome.errors : [];
      current.detail = typeof outcome.detail === "string" ? outcome.detail : null;
      // Two accepted details are a settings save; the credential ones are their own sentences
      // and must not be drawn as "GUARDADO".
      current.saved =
        outcome.accepted === true &&
        current.errors.length === 0 &&
        (current.detail === "saved" || current.detail === "saved_for_session");
      current.savedDetail = current.saved ? outcome.detail : null;
      // The provider asks before overwriting a different pair; this is how the page knows to
      // draw the button that answers it.
      current.confirmReplace =
        outcome.accepted !== true && current.detail === "credentials_confirm_replace";
      if (current.saved) current.draft = {};
      if (outcome.view) current.view = outcome.view;
      draw("ready");
      return;
    }
    if (current.screen === "verify") {
      if (outcome.view) current.view = outcome.view;
      draw("ready");
      return;
    }
    if (outcome.accepted !== true) {
      // Refused, and the reason is the provider's own: a refused run never starts.
      current.report = null;
      current.running = false;
      bodyNode.appendChild(note(String(outcome.detail || COPY.refused).toUpperCase()));
      publish("refused");
      return;
    }
    current.running = true;
    current.report = null;
    current.activity = null;
    current.completed = null;
    current.total = null;
    draw("running");
    poll();
  }

  //: Poll the operation channel until it is no longer running, then draw its report.
  function poll() {
    if (!current) return;
    var mine = sequence;
    timer = setTimeout(function () {
      timer = null;
      if (!current || sequence !== mine) return;
      bridge.invoke("get_progress", {}).then(
        function (snapshot) {
          if (!current || sequence !== mine) return;
          var running = Boolean(snapshot && snapshot.running === true);
          current.running = running;
          current.activity = (snapshot && snapshot.activity) || null;
          current.completed =
            snapshot && typeof snapshot.completed === "number" ? snapshot.completed : null;
          current.total = snapshot && typeof snapshot.total === "number" ? snapshot.total : null;
          if (running) {
            draw("running");
            poll();
            return;
          }
          current.report = (snapshot && snapshot.report) || null;
          draw("done");
        },
        function (error) {
          if (!current || sequence !== mine) return;
          failed(error, "progress");
        }
      );
    }, POLL_MS);
  }

  // --- navigation -----------------------------------------------------------

  //: How many rows the open screen currently offers the pointer and the keyboard.
  function rowCount() {
    if (!current) return 0;
    var view = current.view || {};
    if (current.screen === "history") {
      return current.detail ? 0 : (view.records || []).length;
    }
    if (current.screen === "download" || current.screen === "process") {
      return (view.periods || []).length;
    }
    return 0;
  }

  function choose(index) {
    if (!current) return;
    var rows = rowCount();
    if (rows < 1) return;
    current.index = (index + rows) % rows;
    if (current.screen === "download" || current.screen === "process") {
      var periods = (current.view && current.view.periods) || [];
      if (periods[current.index]) current.period = periods[current.index];
    }
    draw("ready");
  }

  function openRecord() {
    if (!current || current.screen !== "history" || current.detail) return Promise.resolve(null);
    var records = (current.view && current.view.records) || [];
    var record = records[current.index];
    if (!record) return Promise.resolve(null);
    current.detail = record.run_id;
    current.index = 0;
    return query();
  }

  //: `Esc` inside a screen: the detail goes back to the list, a list goes back to the menu.
  function back() {
    if (!current) return false;
    if (current.detail) {
      current.detail = null;
      current.index = 0;
      query();
      return true;
    }
    return close();
  }

  //: Everything the keyboard means while a screen is open. Returns whether it was handled,
  //: so the menu's own handler never acts on a key a screen already used.
  function key(name) {
    if (!current) return false;
    if (name === "Escape") return back();
    if (current.screen === "configure") {
      // Typing belongs to the focused input; a form is not a menu.
      return formKey(name) || name.length === 1;
    }
    if (window.SatScreens && Object.prototype.hasOwnProperty.call(SCREENS, name)) {
      // A menu key is a jump: the surface has one keyboard, not two.
      show(SCREENS[name]);
      return true;
    }
    var digit = /^[1-9]$/.test(name) ? parseInt(name, 10) - 1 : -1;
    if (digit >= 0) {
      choose(digit);
      return true;
    }
    if (name === "ArrowDown") {
      choose(current.index + 1);
      return true;
    }
    if (name === "ArrowUp") {
      choose(current.index - 1);
      return true;
    }
    if (name === "Enter") {
      if (current.screen === "history" && !current.detail) {
        openRecord();
      } else {
        run();
      }
      return true;
    }
    return false;
  }

  // --- the surface ----------------------------------------------------------

  window.SatScreens = {
    //: The screen a menu key names, or `null` for lifecycle keys (`S`).
    screenOf: function (name) {
      return Object.prototype.hasOwnProperty.call(SCREENS, name) ? SCREENS[name] : null;
    },
    open: function (name) {
      var screen = window.SatScreens.screenOf(name);
      if (!screen && Object.prototype.hasOwnProperty.call(TITLES, name)) screen = name;
      if (!screen) return Promise.resolve(null);
      return show(screen);
    },
    close: close,
    back: back,
    isOpen: isOpen,
    key: key,
    //: The open screen's name, for a spec or a probe — never for the product's own logic.
    current: function () {
      return current ? current.screen : null;
    }
  };
})();
