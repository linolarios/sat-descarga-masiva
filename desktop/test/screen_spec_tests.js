// M6-DESKTOP-UI (step 10) — the screen specs, driving the shipped `screens.js`.
//
// The module is the whole subject: it must draw what the bridge answered, send the period a
// person chose, turn a running operation into a drawn report, show a refusal as a refusal,
// and leave nothing behind when it closes. The bridge is scripted per case, so each test
// says exactly what the application answered without pretending to be the application.
(function () {
  "use strict";

  function rows(selector) {
    return Array.prototype.slice.call(document.querySelectorAll(selector));
  }

  function body() {
    return document.getElementById("screen-body");
  }

  function state() {
    return document.getElementById("screen").getAttribute("data-screen-state");
  }

  function wait(ms) {
    return new Promise(function (resolve) {
      setTimeout(resolve, ms);
    });
  }

  function periods() {
    return [
      { year: 2026, month: 11 },
      { year: 2026, month: 10 },
      { year: 2026, month: 9 }
    ];
  }

  //: The header the window paints (`render.js`), which must never disagree with the panel.
  function status() {
    var node = document.querySelector(".status-label");
    return node ? node.textContent : null;
  }

  //: One `[C]` payload, shaped like `screen_contract.screen_view_to_wire`: the settings, the
  //: credentials form, the five prerequisites and the constancia's facts.
  //: `options.selected` is the chosen taxpayer (`""` is the neutral `SELECCIONAR CARPETA`),
  //: `options.offered` the RFC folders on offer and `options.pending` whether a picked pair
  //: waits to be installed (the provider's `credentials_pending` hint).
  function configureView(csf, options) {
    var chosen = options && options.selected !== undefined ? options.selected : "AAA010101AAA";
    var offered = (options && options.offered) || ["AAA010101AAA"];
    var hints = ["password_source_file"];
    if (options && options.pending) hints.push("credentials_pending");
    return {
      fields: [
        { field: "carpeta_datos", value: "sat-datos", options: [], read_only: true, secret: false, action: "folder", group: "configuracion" },
        { field: "cliente", value: chosen, options: offered, read_only: false, secret: false, action: "", group: "configuracion" },
        { field: "carpeta_descargas", value: "descargas", options: [], read_only: false, secret: false, action: "", group: "configuracion" },
        { field: "credencial_rfc", value: "AAA010101AAA", options: [], read_only: false, secret: false, action: "", group: "credenciales" },
        { field: "credencial_cer", value: "AAA010101AAA.cer", options: [], read_only: true, secret: false, action: "certificate", group: "credenciales" },
        { field: "credencial_llave", value: "AAA010101AAA.key", options: [], read_only: true, secret: false, action: "private_key", group: "credenciales" },
        { field: "credencial_password", value: "", options: [], read_only: false, secret: true, action: "", group: "credenciales" }
      ],
      readiness: [
        { item: "contribuyente", ready: true, detail: null },
        { item: "fiel", ready: true, detail: null },
        { item: "csf", ready: csf.estado === "valid", detail: csf.estado === "valid" ? null : "profile_missing" },
        { item: "regimen", ready: csf.estado === "valid", detail: null },
        { item: "catalogo", ready: true, detail: null }
      ],
      hints: hints,
      csf: csf
    };
  }

  //: One `[A]` payload, shaped like `screen_contract.screen_view_to_wire`'s `AccountsView`.
  function accountsView(status, version, accountRows) {
    var blank = accountRows.filter(function (r) { return !r.assigned; });
    return {
      screen: "accounts",
      status: status,
      mapping_version: version,
      detail: null,
      rows: accountRows,
      unassigned_count: blank.length,
      unassigned_roles: blank.map(function (r) { return r.role; })
    };
  }

  window.SpecTests = [
    function () {
      window.__script.query = function (id) {
        return window.Envelope(id, {
          screen: "download",
          periods: periods(),
          available: true,
          detail: null
        });
      };
      return window.SatScreens.open("D").then(function () {
        window.Spec.record("the panel opens", window.SatScreens.isOpen());
        window.Spec.record("the title is the screen's", row(".screen-title") === "DESCARGAR DEL SAT");
        window.Spec.record("one row per offered month", rows("[data-period]").length === 3);
        window.Spec.record(
          "the first offered month is selected",
          rows("[data-period]")[0].getAttribute("data-selected") === "true"
        );
        // The two required dates are native inputs, and they start empty: a prefilled date
        // would be a default the requirement forbids.
        window.Spec.record(
          "there are two date inputs",
          rows('.screen-input[data-field="desde"]').length === 1 &&
            rows('.screen-input[data-field="hasta"]').length === 1
        );
        window.Spec.record(
          "the dates start empty",
          rows('.screen-input[data-field="desde"]')[0].value === "" &&
            rows('.screen-input[data-field="hasta"]')[0].value === ""
        );
        window.Spec.record("the panel publishes what it is", panel().getAttribute("data-screen") === "download");
        window.Spec.record("the footer promises back", row(".cap-label.l3") === "Volver");
        return Promise.resolve();
      });
    },
    function () {
      window.__script.action = function (id, params) {
        window.Spec.record("the action names the screen", params.screen === "download");
        window.Spec.record("the action names run", params.action === "run");
        window.Spec.record(
          "the action sends the typed range",
          params.desde === "2025-01-15" && params.hasta === "2025-03-10"
        );
        window.Spec.record("an offered month is not the request", params.period === undefined);
        return window.Envelope(id, {
          accepted: true,
          detail: null,
          stages: [],
          result: null,
          errors: [],
          view: null
        });
      };
      // A suggestion is a convenience: a digit fills the two dates with that whole month.
      window.Spec.record("a digit selects a suggestion", window.SatScreens.key("2") === true);
      window.Spec.record(
        "the suggestion is selected",
        rows("[data-period]")[1].getAttribute("data-selected") === "true"
      );
      window.Spec.record(
        "the suggestion fills the initial date",
        rows('.screen-input[data-field="desde"]')[0].value === "2026-10-01"
      );
      window.Spec.record(
        "the suggestion fills the final date",
        rows('.screen-input[data-field="hasta"]')[0].value === "2026-10-31"
      );
      // Then a person types any inclusive range; that is exactly what the run sends.
      var desde = rows('.screen-input[data-field="desde"]')[0];
      desde.value = "2025-01-15";
      desde.dispatchEvent(new Event("input", { bubbles: true }));
      var hasta = rows('.screen-input[data-field="hasta"]')[0];
      hasta.value = "2025-03-10";
      hasta.dispatchEvent(new Event("input", { bubbles: true }));
      window.SatScreens.key("Enter");
      return Promise.resolve();
    },
    function () {
      var polls = 0;
      window.__script.progress = function (id) {
        polls += 1;
        if (polls < 2) {
          return window.Envelope(id, {
            operation: "download",
            running: true,
            activity: "polling",
            completed: null,
            total: null,
            sequence: polls,
            period: "2026-10",
            direction: "emitidos",
            phase: "polling",
            report: null
          });
        }
        return window.Envelope(id, {
          operation: "download",
          running: false,
          activity: null,
          completed: null,
          total: null,
          sequence: polls,
          period: null,
          direction: null,
          phase: null,
          report: {
            operation: "download",
            accepted: true,
            finished: true,
            packages: 3,
            documents: 0,
            xmls: 4,
            detail: "ok",
            status: null,
            failed_stage: null,
            stages: [],
            outputs: [],
            units: [
              {
                period: "2026-10",
                direction: "emitidos",
                status: "ok",
                request_id: "r1",
                request_state: "COMPLETED",
                code: null,
                message: null,
                packages: 3,
                xmls: 4,
                error: null,
                detail: null
              },
              {
                period: "2026-10",
                direction: "recibidos",
                status: "empty",
                request_id: "r2",
                request_state: "COMPLETED",
                code: null,
                message: null,
                packages: 0,
                xmls: 0,
                error: null,
                detail: "not_found"
              }
            ]
          }
        });
      };
      return wait(900).then(function () {
        window.Spec.record(
          "a finished operation is drawn, not assumed",
          body().textContent.indexOf("TERMINADA") >= 0
        );
        window.Spec.record("the package count is the report's", body().textContent.indexOf("3") >= 0);
        window.Spec.record("the XML count is its own", body().textContent.indexOf("XML") >= 0);
        window.Spec.record(
          "every unit is drawn, both directions",
          rows("[data-unit]").length === 2 &&
            body().textContent.indexOf("EMITIDOS") >= 0 &&
            body().textContent.indexOf("RECIBIDOS") >= 0
        );
        window.Spec.record(
          "an empty period says so, and is not a failure",
          body().textContent.indexOf("SIN CFDI EN EL PERIODO") >= 0
        );
        window.Spec.record("the panel says it is done", state() === "done");
        return Promise.resolve();
      });
    },
    function () {
      window.Spec.record("escape closes the screen", window.SatScreens.key("Escape") === true);
      window.Spec.record("the panel is closed", window.SatScreens.isOpen() === false);
      window.Spec.record(
        "the footer promises the same thing at every layer",
        row(".cap-label.l3") === "Volver"
      );
      return Promise.resolve();
    },
    // The header is not decoration: it names the state of the *system*, so it has to say how
    // an operation ended — success or failure — instead of keeping whatever the request
    // announced on its way out. Both branches are driven here: an install that lands and one
    // that is refused, each read from the real status line.
    function () {
      var answer = { result: null };
      var pending = { csf: { documento: null, estado: "missing" } };
      window.__script.query = function (id) {
        return window.Envelope(id, configureView(pending.csf, { pending: true }));
      };
      window.__script.action = function (id, params) {
        // The one save writes the settings first and installs second: the install is the
        // step this spec reads, so the settings step is simply accepted.
        if (params.action === "save") {
          return window.Envelope(id, {
            accepted: true, detail: "saved", stages: [], result: null, errors: [],
            view: configureView(pending.csf, { pending: true })
          });
        }
        window.Spec.record("the button sends the install action", params.action === "install");
        return window.Envelope(id, answer.result);
      };
      return window.SatScreens.open("C").then(function () {
        var button = document.querySelector("[data-credentials-install]");
        window.Spec.record(
          "the install button is pressable when the form holds a pair",
          button !== null && button.disabled === false
        );
        answer.result = {
          accepted: true,
          detail: "credentials_installed",
          stages: [],
          result: null,
          errors: [],
          view: configureView({ documento: null, estado: "missing" }, { pending: true })
        };
        button.click();
        return wait(60);
      }).then(function () {
        window.Spec.record(
          "a successful installation reaches the header",
          status() === "CONFIGURACIÓN GUARDADA Y CREDENCIALES INSTALADAS"
        );
        window.Spec.record(
          "no loading sentence survives success",
          body().textContent.indexOf("INSTALANDO CREDENCIALES") < 0
        );
        answer.result = {
          accepted: false,
          detail: "invalid_password",
          stages: [],
          result: null,
          errors: [{ field: "credencial_password", reason: "invalid_password" }],
          view: configureView({ documento: null, estado: "missing" }, { pending: true })
        };
        document.querySelector("[data-credentials-install]").click();
        return wait(60);
      }).then(function () {
        // Settings were saved but the pair was not installed: the sentence must not claim
        // an installation, and it names the corrective action.
        window.Spec.record(
          "a refused installation reaches the header",
          status().indexOf("CONFIGURACIÓN GUARDADA, PERO LAS CREDENCIALES NO SE INSTALARON") === 0 &&
            status().indexOf("LA CONTRASEÑA NO ABRE LA LLAVE") >= 0
        );
        window.Spec.record(
          "a refused installation is drawn in the panel",
          body().textContent.indexOf("LAS CREDENCIALES NO SE INSTALARON") >= 0
        );
        window.Spec.record(
          "a refusal never claims the credentials were installed",
          status().indexOf("CREDENCIALES INSTALADAS") < 0
        );
        window.Spec.record(
          "no loading sentence survives a refusal",
          body().textContent.indexOf("INSTALANDO CREDENCIALES") < 0
        );
      });
    },
    // Choosing a constancia **is** its validation (§1). The panel and the header both say how
    // it ended, and the loading line is gone either way — a refusal is a terminal answer too.
    function () {
      var answer = { result: null };
      window.__script.query = function (id) {
        return window.Envelope(id, configureView({ documento: null, estado: "missing" }));
      };
      window.__script.action = function (id, params) {
        window.Spec.record(
          "choosing the constancia is a pick",
          params.action === "pick" && params.values.file === "csf"
        );
        return window.Envelope(id, answer.result);
      };
      return window.SatScreens.open("C").then(function () {
        var picker = document.querySelector('[data-pick="csf"]');
        window.Spec.record("a missing constancia offers the picker", picker !== null);
        answer.result = {
          accepted: false,
          detail: "csf_rfc_mismatch",
          stages: [],
          result: null,
          errors: [{ field: "csf_archivo", reason: "csf_rfc_mismatch" }],
          view: configureView({ documento: "ajena.pdf", estado: "csf_rfc_mismatch" })
        };
        picker.click();
        return wait(60);
      }).then(function () {
        window.Spec.record(
          "a refused constancia reaches the header",
          status().indexOf("NO SE PUDO VALIDAR LA CONSTANCIA") === 0
        );
        window.Spec.record(
          "the refusal names its reason in the panel",
          body().textContent.indexOf("LA CONSTANCIA ES DE OTRO RFC") >= 0
        );
        window.Spec.record(
          "no loading sentence survives the refusal",
          body().textContent.indexOf("ABRIENDO EL SELECTOR") < 0
        );
        answer.result = {
          accepted: true,
          detail: "csf_imported",
          stages: [],
          result: null,
          errors: [],
          view: configureView({
            documento: "constancia_situacion_fiscal.pdf",
            estado: "valid",
            razon_social: "ACME SA DE CV",
            persona: "Persona Moral",
            regimen: "601",
            obligaciones: null
          })
        };
        document.querySelector('[data-pick="csf"]').click();
        return wait(60);
      }).then(function () {
        window.Spec.record("a validated constancia reaches the header", status() === "CONSTANCIA VALIDADA");
        window.Spec.record(
          "the validated document is drawn",
          body().textContent.indexOf("constancia_situacion_fiscal.pdf") >= 0
        );
        window.Spec.record(
          "no loading sentence survives the import",
          body().textContent.indexOf("ABRIENDO EL SELECTOR") < 0
        );
        window.SatScreens.close();
      });
    },
    // `SELECCIONAR CARPETA` is a neutral state, not a taxpayer: only the data folder and the
    // taxpayer choice are drawn, the registration form exists only after `CREAR CLIENTE`, and
    // cancelling it returns to the neutral state without ever having asked the application.
    function () {
      var actions = [];
      window.__script.query = function (id) {
        return window.Envelope(
          id,
          configureView({ documento: null, estado: "missing" }, { selected: "", offered: ["AAA010101AAA", "BBB020202BBB"] })
        );
      };
      window.__script.action = function (id, params) {
        actions.push(params.action);
        return window.Envelope(id, { accepted: true, detail: "saved", stages: [], result: null, errors: [], view: null });
      };
      return window.SatScreens.open("C").then(function () {
        var text = body().textContent;
        window.Spec.record(
          "the neutral state offers the data folder and the taxpayer choice",
          rows('[data-field="carpeta_datos"]').length === 1 && rows('[data-field="cliente"]').length === 1
        );
        window.Spec.record(
          "the neutral option is the selected one",
          rows('[data-field="cliente"]')[0].value === ""
        );
        window.Spec.record(
          "no taxpayer data is drawn with nobody selected",
          rows('[data-field="credencial_cer"]').length === 0 &&
            rows('[data-field="credencial_llave"]').length === 0 &&
            rows('[data-field="carpeta_descargas"]').length === 0 &&
            text.indexOf("AAA010101AAA.cer") < 0 &&
            text.indexOf("CONSTANCIA DE SITUACIÓN FISCAL") < 0 &&
            text.indexOf("ESTADO DE LA CONFIGURACIÓN") < 0
        );
        window.Spec.record("nothing can be saved or installed yet", rows("[data-credentials-install]").length === 0);
        window.Spec.record(
          "the registration form is not drawn before CREAR CLIENTE",
          rows('[data-field="credencial_rfc"]').length === 0 && rows("[data-create-client]").length === 1
        );
        window.Spec.record(
          "CREAR CLIENTE is the explicit action",
          rows("[data-create-client]")[0].textContent === "CREAR CLIENTE"
        );
        rows("[data-create-client]")[0].click();
        window.Spec.record(
          "CREAR CLIENTE opens the registration form",
          rows('[data-field="credencial_rfc"]').length === 1 && rows("[data-credentials-install]").length === 1
        );
        window.Spec.record(
          "the one main button is GUARDAR CONFIGURACIÓN",
          rows("[data-credentials-install]")[0].textContent === "GUARDAR CONFIGURACIÓN"
        );
        window.Spec.record(
          "the incomplete registration cannot be saved",
          rows("[data-credentials-install]")[0].disabled === true
        );
        rows("[data-create-cancel]")[0].click();
        window.Spec.record(
          "cancelling returns to the neutral state",
          rows('[data-field="credencial_rfc"]').length === 0 && rows("[data-create-client]").length === 1
        );
        window.Spec.record("opening and cancelling the form asks nothing of the application", actions.length === 0);
        window.SatScreens.close();
      });
    },
    // Switching taxpayers drops the previous view before the request leaves: while the new one
    // is being resolved nothing of the old one is on screen, and the answer is the new one's.
    function () {
      var during = { text: null, status: null };
      var other = configureView({ documento: "constancia-b.pdf", estado: "valid" }, { selected: "BBB020202BBB", offered: ["AAA010101AAA", "BBB020202BBB"] });
      other.fields[3].value = "BBB020202BBB";
      other.fields[4].value = "BBB020202BBB.cer";
      other.fields[5].value = "BBB020202BBB.key";
      window.__script.query = function (id) {
        return window.Envelope(
          id,
          configureView({ documento: "constancia-a.pdf", estado: "valid" }, { offered: ["AAA010101AAA", "BBB020202BBB"] })
        );
      };
      window.__script.action = function (id, params) {
        window.Spec.record(
          "choosing a taxpayer saves exactly the choice",
          params.action === "save" && params.values.cliente === "BBB020202BBB"
        );
        during.text = body().textContent;
        during.status = status();
        return window.Envelope(id, { accepted: true, detail: "saved", stages: [], result: null, errors: [], view: other });
      };
      return window.SatScreens.open("C").then(function () {
        window.Spec.record("the first taxpayer is drawn", body().textContent.indexOf("AAA010101AAA.cer") >= 0);
        var select = rows('[data-field="cliente"]')[0];
        select.value = "BBB020202BBB";
        select.dispatchEvent(new Event("change", { bubbles: true }));
        return wait(60);
      }).then(function () {
        window.Spec.record(
          "no file of the previous taxpayer is on screen while the new one resolves",
          during.text !== null &&
            during.text.indexOf("AAA010101AAA") < 0 &&
            during.text.indexOf("constancia-a.pdf") < 0 &&
            during.text.indexOf("CAMBIANDO DE CLIENTE") >= 0
        );
        window.Spec.record("the header says the switch is in progress", during.status === "CAMBIANDO DE CLIENTE...");
        var text = body().textContent;
        window.Spec.record(
          "the new taxpayer's files and constancia are drawn",
          text.indexOf("BBB020202BBB.cer") >= 0 && text.indexOf("constancia-b.pdf") >= 0
        );
        window.Spec.record(
          "nothing of the previous taxpayer survives the switch",
          text.indexOf("AAA010101AAA.cer") < 0 &&
            text.indexOf("AAA010101AAA.key") < 0 &&
            text.indexOf("constancia-a.pdf") < 0
        );
        window.Spec.record("the switch is reported", status() === "CLIENTE SELECCIONADO: BBB020202BBB");
        window.SatScreens.close();
      });
    },
    // `GUARDAR CONFIGURACIÓN` is one workflow: one save and one install per click, in that
    // order, and a second click while it is in flight starts nothing.
    function () {
      var calls = [];
      window.__script.query = function (id) {
        return window.Envelope(id, configureView({ documento: null, estado: "missing" }, { pending: true }));
      };
      window.__script.action = function (id, params) {
        calls.push(params.action);
        return window.Envelope(id, {
          accepted: true,
          detail: params.action === "install" ? "credentials_installed" : "saved",
          stages: [],
          result: null,
          errors: [],
          view: configureView({ documento: null, estado: "missing" }, { pending: true })
        });
      };
      return window.SatScreens.open("C").then(function () {
        var button = rows("[data-credentials-install]")[0];
        button.click();
        button.click();
        return wait(80);
      }).then(function () {
        window.Spec.record("one click runs one save then one install", calls.join(",") === "save,install");
        window.Spec.record(
          "the single outcome is reported as saved and installed",
          status() === "CONFIGURACIÓN GUARDADA Y CREDENCIALES INSTALADAS"
        );
        window.Spec.record(
          "no saving sentence survives the outcome",
          body().textContent.indexOf("GUARDANDO CONFIGURACIÓN") < 0 && status().indexOf("GUARDANDO") < 0
        );
        window.SatScreens.close();
      });
    },
    // Each known installation failure is its own sentence, with the corrective action, drawn in
    // the panel and on the header. A code the page does not know is never printed as an
    // identifier, and no sentence claims an installation that did not happen.
    function () {
      var cases = [
        ["missing_certificate", "FALTA EL CERTIFICADO"],
        ["certificate_unreadable", "EL CERTIFICADO NO SE PUEDE LEER"],
        ["missing_private_key", "FALTA LA LLAVE PRIVADA"],
        ["private_key_unreadable", "LA LLAVE NO SE PUEDE LEER"],
        ["missing_password", "FALTA LA CONTRASEÑA DE LA LLAVE"],
        ["invalid_password", "LA CONTRASEÑA NO ABRE LA LLAVE"],
        ["private_key_mismatch", "LA LLAVE NO CORRESPONDE AL CERTIFICADO"],
        ["rfc_mismatch", "EL CERTIFICADO ES DE OTRO RFC"],
        ["csf_unavailable", "FALTA LA CONSTANCIA"],
        ["csf_unreadable", "NO SE PUEDE LEER LA CONSTANCIA"],
        ["csf_not_a_constancia", "EL ARCHIVO NO ES UNA CONSTANCIA VÁLIDA"],
        ["csf_rfc_mismatch", "LA CONSTANCIA ES DE OTRO RFC"],
        ["filesystem_error", "REVISE LOS PERMISOS"],
        ["internal_error", "ERROR INTERNO"]
      ];
      var next = { code: null };
      var seen = {};
      window.__script.query = function (id) {
        return window.Envelope(id, configureView({ documento: null, estado: "missing" }, { pending: true }));
      };
      window.__script.action = function (id, params) {
        if (params.action === "save") {
          return window.Envelope(id, { accepted: true, detail: "saved", stages: [], result: null, errors: [], view: null });
        }
        return window.Envelope(id, {
          accepted: false,
          detail: next.code,
          stages: [],
          result: null,
          errors: [{ field: "credenciales", reason: next.code }],
          view: configureView({ documento: null, estado: "missing" }, { pending: true })
        });
      };
      function attempt(index) {
        if (index >= cases.length) return Promise.resolve();
        next.code = cases[index][0];
        rows("[data-credentials-install]")[0].click();
        return wait(50).then(function () {
          var shown = status() || "";
          seen[cases[index][0]] = shown;
          window.Spec.record(
            "the failure " + cases[index][0] + " has its own actionable sentence",
            shown.indexOf(cases[index][1]) >= 0 && body().textContent.indexOf(cases[index][1]) >= 0
          );
          window.Spec.record(
            "the failure " + cases[index][0] + " is never drawn as an identifier",
            shown.indexOf(cases[index][0]) < 0 && shown.indexOf("CREDENCIALES INSTALADAS") < 0
          );
          return attempt(index + 1);
        });
      }
      return window.SatScreens.open("C").then(function () {
        return attempt(0);
      }).then(function () {
        var distinct = {};
        Object.keys(seen).forEach(function (code) {
          distinct[seen[code]] = true;
        });
        window.Spec.record("no two failures collapse into one message", Object.keys(distinct).length === cases.length);
        window.SatScreens.close();
      });
    },
    // An unexpected failure (the transport itself failing) is a terminal answer as well: the
    // loading sentence goes, the error is drawn safely, and the panel is not left busy — a
    // second attempt is sent instead of being swallowed.
    function () {
      var sent = [];
      var mode = { fail: true };
      window.__script.query = function (id) {
        return window.Envelope(id, configureView({ documento: null, estado: "missing" }, { pending: true }));
      };
      window.__script.action = function (id, params) {
        sent.push(params.action);
        if (mode.fail) {
          return { id: id, ok: false, error: { code: "OPERATION_FAILED", message: "Traceback: secret-key-material" } };
        }
        return window.Envelope(id, { accepted: true, detail: "saved", stages: [], result: null, errors: [], view: null });
      };
      return window.SatScreens.open("C").then(function () {
        rows("[data-credentials-install]")[0].click();
        return wait(60);
      }).then(function () {
        var text = body().textContent;
        window.Spec.record("the unexpected failure is drawn as an error", state() === "error");
        window.Spec.record(
          "the unexpected failure is a safe sentence",
          text.indexOf("ERROR AL PROCESAR") >= 0 &&
            text.indexOf("Traceback") < 0 &&
            text.indexOf("secret-key-material") < 0 &&
            (status() || "").indexOf("secret-key-material") < 0
        );
        window.Spec.record(
          "no loading sentence survives the unexpected failure",
          text.indexOf("GUARDANDO CONFIGURACIÓN") < 0 && (status() || "").indexOf("GUARDANDO") < 0
        );
        window.Spec.record("the header carries the same verdict", status() === "ERROR AL PROCESAR");
        window.SatScreens.close();
        mode.fail = false;
        return window.SatScreens.open("C");
      }).then(function () {
        sent.length = 0;
        rows("[data-credentials-install]")[0].click();
        return wait(60);
      }).then(function () {
        window.Spec.record("the next attempt is sent: nothing was left busy", sent[0] === "save");
        window.SatScreens.close();
      });
    },
    function () {
      // An operation outlives its panel: opening [D] while a run is in flight draws that run
      // (with the bounded wait said out loud) instead of an idle form.
      window.__script.query = function (id) {
        return window.Envelope(id, { screen: "download", periods: periods(), available: true, detail: null });
      };
      window.__script.progress = function (id) {
        return window.Envelope(id, {
          operation: "download",
          running: true,
          activity: "polling",
          completed: null,
          total: null,
          sequence: 1,
          period: "2026-10",
          direction: "emitidos",
          phase: "polling",
          report: null
        });
      };
      return window.SatScreens.open("D").then(function () {
        return wait(120);
      }).then(function () {
        var text = body().textContent;
        window.Spec.record("a run in flight is redrawn on reopening", state() === "running");
        window.Spec.record("the reconnected run says it is running", text.indexOf("EN CURSO") >= 0);
        window.Spec.record(
          "the one-hour wait limit is stated",
          text.indexOf("LÍMITE DE ESPERA") >= 0 && text.indexOf("1 HORA POR SOLICITUD") >= 0
        );
        window.Spec.record(
          "the footer awaits the engine while it runs",
          row("#screen-foot") === "ESPERANDO AL MOTOR"
        );
        window.SatScreens.close();
      });
    },
    function () {
      // A FIEL refusal is a sentence, never a raw code, and it frees the footer again.
      window.__script.progress = function (id) {
        return window.Envelope(id, {
          operation: "download",
          running: false,
          activity: null,
          completed: null,
          total: null,
          sequence: 0,
          period: null,
          direction: null,
          phase: null,
          report: null
        });
      };
      window.__script.action = function (id) {
        return window.Envelope(id, {
          accepted: false,
          detail: "missing_password",
          stages: [],
          result: null,
          errors: [],
          view: null
        });
      };
      return window.SatScreens.open("D").then(function () {
        return wait(60);
      }).then(function () {
        window.SatScreens.key("2");
        window.SatScreens.key("Enter");
        return wait(120);
      }).then(function () {
        var text = body().textContent;
        window.Spec.record("the refusal is drawn as a refusal", state() === "refused");
        window.Spec.record("the raw FIEL code is never drawn", text.indexOf("missing_password") < 0);
        window.Spec.record("the refusal is a sentence", text.trim().length > 0);
        window.Spec.record(
          "the footer stops awaiting the engine after a refusal",
          row("#screen-foot") === "ENTER · EJECUTAR    ESC · VOLVER"
        );
        window.SatScreens.close();
      });
    },
    function () {
      // A slow request says how long it has waited, and a finished run explains each unit:
      // a period already on disk, and the two ways SAT refuses to repeat a request.
      var polls = 0;
      function unit(period, direction, status, extra) {
        var base = {
          period: period,
          direction: direction,
          status: status,
          request_id: null,
          request_state: null,
          code: null,
          message: null,
          packages: 0,
          xmls: 0,
          error: null,
          detail: null
        };
        Object.keys(extra || {}).forEach(function (key) {
          base[key] = extra[key];
        });
        return base;
      }
      window.__script.query = function (id) {
        return window.Envelope(id, { screen: "download", periods: periods(), available: true, detail: null });
      };
      window.__script.action = function (id) {
        return window.Envelope(id, {
          accepted: true,
          detail: null,
          stages: [],
          result: null,
          errors: [],
          view: null
        });
      };
      window.__script.progress = function (id) {
        polls += 1;
        if (polls < 3) {
          return window.Envelope(id, {
            operation: "download",
            running: true,
            activity: "polling",
            completed: null,
            total: null,
            sequence: polls,
            period: "2026-10",
            direction: "recibidos",
            phase: "polling",
            waited_seconds: 750,
            report: null
          });
        }
        return window.Envelope(id, {
          operation: "download",
          running: false,
          activity: null,
          completed: null,
          total: null,
          sequence: polls,
          period: null,
          direction: null,
          phase: null,
          waited_seconds: null,
          report: {
            operation: "download",
            accepted: true,
            finished: true,
            packages: 0,
            documents: 0,
            xmls: 0,
            detail: "incomplete",
            status: null,
            failed_stage: null,
            stages: [],
            outputs: [],
            units: [
              unit("2026-10", "emitidos", "already_downloaded"),
              unit("2026-10", "recibidos", "failed", {
                code: "5005",
                message: "Solicitud duplicada",
                detail: "sat_duplicate_request"
              }),
              unit("2026-09", "emitidos", "failed", {
                code: "5002",
                message: "Se agotaron las solicitudes",
                detail: "sat_lifetime_limit"
              })
            ]
          }
        });
      };
      return window.SatScreens.open("D").then(function () {
        return wait(60);
      }).then(function () {
        window.SatScreens.key("2");
        window.SatScreens.key("Enter");
        return wait(400);
      }).then(function () {
        window.Spec.record("the run is drawn as running", state() === "running");
        window.Spec.record(
          "the time already waited is said against the limit",
          body().textContent.indexOf("12 MIN DE 60") >= 0
        );
        return wait(900);
      }).then(function () {
        var text = body().textContent;
        window.Spec.record("the run finishes", state() === "done");
        window.Spec.record("a period on disk says it is already downloaded", text.indexOf("YA DESCARGADO") >= 0);
        window.Spec.record(
          "a registered request is explained",
          text.indexOf("EL SAT YA TIENE ESTA SOLICITUD REGISTRADA") >= 0 && text.indexOf("SAT 5005") >= 0
        );
        window.Spec.record(
          "the lifetime limit is explained",
          text.indexOf("LÍMITE DE POR VIDA") >= 0 && text.indexOf("SAT 5002") >= 0
        );
        window.Spec.record(
          "no raw reason code is drawn",
          text.indexOf("sat_duplicate_request") < 0 && text.indexOf("sat_lifetime_limit") < 0
        );
        window.SatScreens.close();
      });
    },
    // `[A]` with no chart: the one offer is GENERAR (plus IMPORTAR… and VOLVER); no row, no
    // count and no save button are drawn for a file that does not exist.
    function () {
      window.__script.query = function (id) {
        return window.Envelope(id, accountsView("sin_catalogo", null, []));
      };
      return window.SatScreens.open("A").then(function () {
        var text = body().textContent;
        window.Spec.record("the title names the screen", row("#screen-title") === "CATÁLOGO DE CUENTAS");
        window.Spec.record("the status says there is no chart", text.indexOf("SIN CATÁLOGO") >= 0);
        window.Spec.record("GENERAR is offered", rows('[data-chart-action="generate"]').length === 1);
        window.Spec.record("no save button without a chart", rows('[data-chart-action="save"]').length === 0);
        window.Spec.record("no account row without a chart", rows("[data-role-input]").length === 0);
        window.Spec.record("no unassigned count without a chart", rows('[data-unassigned="true"]').length === 0);
        window.Spec.record(
          "IMPORTAR… and VOLVER are always offered",
          rows('[data-chart-action="import"]').length === 1 && rows('[data-chart-action="back"]').length === 1
        );
        window.SatScreens.close();
      });
    },
    // `[A]` with a draft: one input per role, a blank is SIN ASIGNAR (not an error), and the
    // count follows what is typed *now* while nothing is sent until GUARDAR.
    function () {
      var sent = [];
      window.__script.query = function (id) {
        return window.Envelope(
          id,
          accountsView("borrador", "1", [
            { role: "ingreso", account: "", assigned: false },
            { role: "iva_trasladado", account: "208-01", assigned: true },
            { role: "bancos", account: "", assigned: false }
          ])
        );
      };
      window.__script.action = function (id, params) {
        sent.push(params);
        return window.Envelope(id, { accepted: true, detail: "saved", stages: [], result: null, errors: [], view: null });
      };
      return window.SatScreens.open("A").then(function () {
        var inputs = rows("[data-role-input]");
        window.Spec.record("one input per role", inputs.length === 3);
        window.Spec.record("the saved account is the input's value", inputs[1].value === "208-01");
        window.Spec.record("the status says draft with its version", body().textContent.indexOf("BORRADOR v1") >= 0);
        window.Spec.record(
          "the count starts at the blanks",
          document.querySelector('[data-unassigned="true"] .value').textContent === "2"
        );
        window.Spec.record(
          "a blank row says SIN ASIGNAR and not an error",
          rows(".screen-hint").filter(function (n) { return n.textContent === "SIN ASIGNAR"; }).length === 2 &&
            rows(".screen-error").length === 0
        );
        inputs[0].value = "401-01";
        inputs[0].dispatchEvent(new Event("input", { bubbles: true }));
        window.Spec.record(
          "typing updates the count live",
          document.querySelector('[data-unassigned="true"] .value').textContent === "1"
        );
        window.Spec.record("nothing is sent while typing", sent.length === 0);
        rows('[data-chart-action="save"]')[0].click();
        return wait(60);
      }).then(function () {
        var save = sent.filter(function (p) { return p.action === "save"; })[0];
        window.Spec.record("GUARDAR sends one save", sent.length === 1 && !!save && save.screen === "accounts");
        window.Spec.record(
          "the save carries every row, typed or saved",
          !!save &&
            save.values.ingreso === "401-01" &&
            save.values.iva_trasladado === "208-01" &&
            save.values.bancos === ""
        );
        window.SatScreens.close();
      });
    },
    // A refused save names the row at fault, keeps what was typed and says the file is
    // unchanged. Nothing typed is lost to a refusal.
    function () {
      window.__script.query = function (id) {
        return window.Envelope(
          id,
          accountsView("borrador", "1", [
            { role: "ingreso", account: "", assigned: false },
            { role: "bancos", account: "", assigned: false }
          ])
        );
      };
      window.__script.action = function (id) {
        return window.Envelope(id, {
          accepted: false,
          detail: "invalid_chart",
          stages: [],
          result: null,
          errors: [{ field: "cuenta.ingreso", reason: "malformed_clave" }],
          view: null
        });
      };
      return window.SatScreens.open("A").then(function () {
        var input = rows('[data-role-input="ingreso"]')[0];
        input.value = "4";
        input.dispatchEvent(new Event("input", { bubbles: true }));
        rows('[data-chart-action="save"]')[0].click();
        return wait(60);
      }).then(function () {
        var fault = rows('[data-role="ingreso"] .screen-error');
        window.Spec.record(
          "the refusal is drawn on the row at fault",
          fault.length === 1 && fault[0].textContent === "LA CLAVE NO TIENE 8 DÍGITOS"
        );
        window.Spec.record(
          "the other row carries no error",
          rows('[data-role="bancos"] .screen-error').length === 0
        );
        window.Spec.record("what was typed is kept", rows('[data-role-input="ingreso"]')[0].value === "4");
        window.Spec.record(
          "the file is said to be unchanged",
          body().textContent.indexOf("NO SE CAMBIÓ EL ARCHIVO GUARDADO") >= 0
        );
        window.SatScreens.close();
      });
    },
    // GENERAR on an empty installation draws the new draft the application answered with.
    function () {
      var asked = [];
      window.__script.query = function (id) {
        return window.Envelope(id, accountsView("sin_catalogo", null, []));
      };
      window.__script.action = function (id, params) {
        asked.push(params.action);
        return window.Envelope(id, {
          accepted: true,
          detail: "chart_generated",
          stages: [],
          result: null,
          errors: [],
          view: accountsView("borrador", "1", [{ role: "ingreso", account: "", assigned: false }])
        });
      };
      return window.SatScreens.open("A").then(function () {
        rows('[data-chart-action="generate"]')[0].click();
        return wait(60);
      }).then(function () {
        window.Spec.record("GENERAR asks the application once", asked.length === 1 && asked[0] === "generate");
        window.Spec.record("the draft's rows are drawn", rows("[data-role-input]").length === 1);
        window.Spec.record("GUARDAR replaces GENERAR", rows('[data-chart-action="save"]').length === 1 && rows('[data-chart-action="generate"]').length === 0);
        window.Spec.record(
          "the generated sentence is said",
          body().textContent.indexOf("CATÁLOGO GENERADO") >= 0
        );
        window.SatScreens.close();
      });
    },
    // IMPORTAR… is two asks, the picker then the import; a cancelled picker stops there.
    function () {
      var asked = [];
      var cancel = true;
      window.__script.query = function (id) {
        return window.Envelope(id, accountsView("sin_catalogo", null, []));
      };
      window.__script.action = function (id, params) {
        asked.push(params.action);
        if (params.action === "pick") {
          return window.Envelope(id, {
            accepted: !cancel,
            detail: cancel ? "file_cancelled" : "file_chosen",
            stages: [],
            result: null,
            errors: [],
            view: null
          });
        }
        return window.Envelope(id, {
          accepted: true,
          detail: "chart_imported",
          stages: [],
          result: null,
          errors: [],
          view: accountsView("completo", "1", [{ role: "ingreso", account: "401-01", assigned: true }])
        });
      };
      return window.SatScreens.open("A").then(function () {
        rows('[data-chart-action="import"]')[0].click();
        return wait(60);
      }).then(function () {
        window.Spec.record("a cancelled picker never imports", asked.length === 1 && asked[0] === "pick");
        window.Spec.record(
          "the cancellation is said",
          body().textContent.indexOf("NO SE ELIGIÓ ARCHIVO") >= 0
        );
        cancel = false;
        rows('[data-chart-action="import"]')[0].click();
        return wait(60);
      }).then(function () {
        window.Spec.record(
          "a chosen file is then imported",
          asked.join(",") === "pick,pick,import"
        );
        window.Spec.record("the imported chart is drawn complete", body().textContent.indexOf("COMPLETO v1") >= 0);
        window.SatScreens.close();
      });
    },
    // VOLVER and Escape both leave `[A]`; a bare letter typed in a field is the field's, not
    // a menu jump.
    function () {
      window.__script.query = function (id) {
        return window.Envelope(id, accountsView("borrador", "1", [{ role: "ingreso", account: "", assigned: false }]));
      };
      return window.SatScreens.open("A").then(function () {
        window.Spec.record("a letter typed in a field is handled by the screen", window.SatScreens.key("D") === true);
        window.Spec.record("the screen stays on [A]", row("#screen-title") === "CATÁLOGO DE CUENTAS");
        rows('[data-chart-action="back"]')[0].click();
        window.Spec.record("VOLVER closes the screen", !panel().classList.contains("is-open"));
      });
    },
    // `[C]` points at `[A]` when the chart is the next thing to do, and only then.
    function () {
      var view = configureView({ documento: "constancia.pdf", estado: "valid" });
      view.readiness[4] = { item: "catalogo", ready: false, detail: "mapping_unavailable" };
      window.__script.query = function (id) {
        return window.Envelope(id, view);
      };
      return window.SatScreens.open("C").then(function () {
        var text = body().textContent;
        window.Spec.record("the processing note points at [A]", text.indexOf("(SOLO PARA PROCESAR) → [A]") >= 0);
        window.SatScreens.close();
      });
    },
    function () {
      window.__script.query = function (id) {
        return window.Envelope(id, configureView({ documento: "constancia.pdf", estado: "valid" }));
      };
      return window.SatScreens.open("C").then(function () {
        window.Spec.record("a ready chart points nowhere", body().textContent.indexOf("→ [A]") < 0);
        window.SatScreens.close();
      });
    }
  ];
})();
