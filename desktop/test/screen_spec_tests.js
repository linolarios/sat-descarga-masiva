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
        window.Spec.record("one row per period", rows("[data-period]").length === 3);
        window.Spec.record(
          "the first period is selected",
          rows("[data-period]")[0].getAttribute("data-selected") === "true"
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
          "the action carries the chosen period",
          Boolean(params.period) && params.period.month === 10
        );
        return window.Envelope(id, {
          accepted: true,
          detail: null,
          stages: [],
          result: null,
          errors: [],
          view: null
        });
      };
      window.Spec.record("a digit moves the selection", window.SatScreens.key("2") === true);
      window.Spec.record(
        "the second period is selected",
        rows(".screen-line")[1].getAttribute("data-selected") === "true"
      );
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
            activity: "descargando",
            completed: null,
            total: null,
            sequence: polls,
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
          report: {
            operation: "download",
            accepted: true,
            finished: true,
            packages: 3,
            documents: 0,
            detail: "ok",
            status: null,
            failed_stage: null,
            stages: []
          }
        });
      };
      return wait(900).then(function () {
        window.Spec.record(
          "a finished operation is drawn, not assumed",
          body().textContent.indexOf("TERMINADA") >= 0
        );
        window.Spec.record("the package count is the report's", body().textContent.indexOf("3") >= 0);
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
    }
  ];
})();
