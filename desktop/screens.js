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
    configure: "CONFIGURACION"
  };

  //: Field labels for the configuration screen, and the reason codes a save can answer.
  var FIELD_NAMES = {
    cliente: "CLIENTE",
    carpeta_descargas: "CARPETA DE DESCARGAS",
    ejercicio: "EJERCICIO",
    regimen: "REGIMEN"
  };
  var REASONS = {
    required: "OBLIGATORIO",
    too_long: "DEMASIADO LARGO",
    unknown_field: "CAMPO DESCONOCIDO",
    absolute_path: "USA SOLO UN NOMBRE DE CARPETA",
    traversal: "LA CARPETA NO PUEDE SALIR DE AQUI",
    separator: "SIN BARRAS: SOLO UN NOMBRE",
    no_values: "NO HAY NADA QUE GUARDAR",
    storage_unavailable: "NO SE PUDO ESCRIBIR"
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

  var COPY = {
    loading: "CONSULTANDO...",
    refused: "NO DISPONIBLE",
    running: "OPERACION EN CURSO",
    noPeriods: "SIN PERIODOS",
    noRuns: "SIN EJECUCIONES EN ESTA SESION",
    noChecks: "SIN COMPROBACIONES",
    saved: "GUARDADO PARA ESTA SESION",
    downloads: "PAQUETES",
    documents: "DOCUMENTOS",
    nothing: "\u2014"
  };

  var panel = document.getElementById("screen");
  var titleNode = document.getElementById("screen-title");
  var hintNode = document.getElementById("screen-hint");
  var bodyNode = document.getElementById("screen-body");
  var footNode = document.getElementById("screen-foot");
  var surface = document.getElementById("design-surface");
  var caps = {
    move: document.querySelector(".cap-label.l1"),
    act: document.querySelector(".cap-label.l2"),
    back: document.querySelector(".cap-label.l3")
  };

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

  //: The panel's own state, in the DOM: what the specs and the pixel probes read.
  function publish(state) {
    if (!panel) return;
    panel.setAttribute("data-screen", current ? current.screen : "");
    panel.setAttribute("data-screen-state", state || "");
  }

  // --- opening and closing --------------------------------------------------

  function paintCaps(opened) {
    // The footer keycaps promise what the keys do; inside a screen `Esc` goes back to the
    // menu instead of closing the window, and `Enter` runs instead of selecting.
    if (caps.act) caps.act.textContent = opened ? "Ejecutar" : "Seleccionar";
    if (caps.back) caps.back.textContent = opened ? "Volver" : "Salir";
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
      bodyNode.appendChild(note("ERROR: " + code));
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
      // The provider's own answer: an unavailable screen is not a hidden one.
      bodyNode.appendChild(note(COPY.refused + (view.detail ? ": " + view.detail : "")));
    }
    drawOperation();
  }

  function drawOperation() {
    if (!bodyNode) return;
    if (current.running) {
      bodyNode.appendChild(line("", "ESTADO", COPY.running));
      if (current.activity) bodyNode.appendChild(line("", "ACTIVIDAD", String(current.activity)));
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
      bodyNode.appendChild(line("", "ETAPA FALLIDA", String(report.failed_stage)));
    }
    if (Array.isArray(report.stages) && report.stages.length) {
      bodyNode.appendChild(rule());
      report.stages.forEach(function (stage) {
        bodyNode.appendChild(
          line("", String(stage.stage).toUpperCase(), countsText(stage.counts))
        );
        if (stage.message) bodyNode.appendChild(note(String(stage.message).toUpperCase()));
      });
    }
    if (Array.isArray(report.outputs) && report.outputs.length) {
      bodyNode.appendChild(rule());
      report.outputs.forEach(function (name) {
        bodyNode.appendChild(line("", "ARCHIVO", String(name)));
      });
    }
    if (report.detail) bodyNode.appendChild(note(String(report.detail).toUpperCase()));
    if (footNode) footNode.textContent = "ENTER · EJECUTAR    ESC · VOLVER";
  }

  //: A stage's counters, in the order the stage wrote them: `parsed=1 quarantined=1`.
  function countsText(counts) {
    if (!counts || typeof counts !== "object") return COPY.nothing;
    return Object.keys(counts)
      .map(function (key) {
        return key + "=" + counts[key];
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
    if (view.detail === "no_runs" || !records.length) {
      bodyNode.appendChild(note(COPY.noRuns));
    }
    records.forEach(function (record, index) {
      var selected = index === current.index;
      var row = line(
        "[" + (index + 1) + "]",
        periodText(record.period),
        outcomeText(record.outcome) + " · " + countText(record.documents) + " DOC",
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
    bodyNode.appendChild(note("HISTORIAL DE PROCESOS DE ESTA SESION"));
    if (footNode) footNode.textContent = "ENTER · ABRIR    ESC · VOLVER";
  }

  function drawRecord(record) {
    if (!record) {
      bodyNode.appendChild(note(COPY.noRuns));
      return;
    }
    bodyNode.appendChild(line("", "PROCESO", String(record.run_id)));
    bodyNode.appendChild(line("", "PERIODO", periodText(record.period)));
    bodyNode.appendChild(line("", "ESTADO", outcomeText(record.outcome)));
    bodyNode.appendChild(line("", COPY.documents, countText(record.documents)));
    bodyNode.appendChild(line("", COPY.downloads, countText(record.packages)));
    if (record.detail) bodyNode.appendChild(note(String(record.detail).toUpperCase()));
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
        String(check.check).toUpperCase(),
        check.ok ? "OK" : String(check.detail || "FALLO").toUpperCase()
      );
      row.setAttribute("data-check", String(check.check));
      row.setAttribute("data-ok", check.ok ? "true" : "false");
      if (!check.ok) row.classList.add("is-quiet");
      bodyNode.appendChild(row);
    });
    if (view.detail) bodyNode.appendChild(note(String(view.detail).toUpperCase()));
    if (footNode) footNode.textContent = "ENTER · REVISAR DE NUEVO    ESC · VOLVER";
  }

  // --- configuration --------------------------------------------------------

  function drawForm(view) {
    var fields = Array.isArray(view.fields) ? view.fields : [];
    if (!current.draft) current.draft = {};
    if (!fields.length) bodyNode.appendChild(note("SIN CAMPOS"));
    fields.forEach(function (field, index) {
      var row = el("div", "screen-form-row");
      row.appendChild(el("span", "name", fieldName(field.field)));
      var input = el("input", "screen-input");
      input.type = "text";
      input.setAttribute("data-field", field.field);
      input.setAttribute("aria-label", fieldName(field.field));
      input.value =
        current.draft[field.field] === undefined ? field.value : current.draft[field.field];
      input.addEventListener("focus", function () {
        current.index = index;
        paintFocus();
      });
      input.addEventListener("input", function () {
        current.draft[field.field] = input.value;
        current.saved = false;
        current.errors = [];
      });
      input.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          back();
          event.preventDefault();
          return;
        }
        var handled = formKey(event.key);
        if (handled) event.preventDefault();
      });
      row.appendChild(input);
      bodyNode.appendChild(row);

      var error = errorFor(field.field);
      if (error) bodyNode.appendChild(note(fieldName(field.field) + ": " + error));
    });
    bodyNode.appendChild(rule());
    var formError = errorFor(null);
    if (formError) bodyNode.appendChild(note(formError));
    if (current.saved) bodyNode.appendChild(note(COPY.saved));
    if (footNode) footNode.textContent = "TAB · CAMPO    ENTER · GUARDAR    ESC · VOLVER";
    paintFocus();
    focusField(current.index);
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
  function submitted() {
    var values = {};
    var fields = (current.view && current.view.fields) || [];
    fields.forEach(function (field) {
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
      current.saved = outcome.accepted === true && current.errors.length === 0;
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
