// M6-DESKTOP-P1 — the spec-page harness (desktop/test/bridge_spec_*.html).
//
// A result is written into the DOM, not into a console: `run_browser_tests.sh` runs
// Chrome headless, dumps the DOM and reads `data-result` off <html>. A page that
// fails to finish leaves no `data-result` at all, which the runner treats as a
// failure — silence is never a pass.
(function () {
  "use strict";

  var results = [];
  var resultsRoot = null;
  var summaryRoot = null;

  function root() {
    if (resultsRoot === null) resultsRoot = document.getElementById("results");
    return resultsRoot;
  }

  function record(name, ok, detail) {
    results.push({ name: name, ok: !!ok, detail: detail || "" });
    var line = document.createElement("div");
    line.className = ok ? "pass" : "fail";
    line.textContent = (ok ? "PASS " : "FAIL ") + name + (detail ? " -- " + detail : "");
    root().appendChild(line);
  }

  function finish() {
    if (summaryRoot === null) summaryRoot = document.getElementById("summary");
    var failed = results.filter(function (r) {
      return !r.ok;
    });
    document.documentElement.setAttribute("data-result", failed.length === 0 ? "pass" : "fail");
    summaryRoot.textContent =
      (failed.length === 0 ? "PASS " : "FAIL ") + results.length + " checks";
  }

  function expectRejection(name, promise, code) {
    return promise.then(
      function () {
        record(name, false, "resolved but should have rejected");
      },
      function (error) {
        record(name, error && error.code === code, "code=" + (error && error.code));
      }
    );
  }

  window.Spec = {
    record: record,
    finish: finish,
    expectRejection: expectRejection,
    run: function (steps) {
      steps
        .reduce(function (chain, step) {
          return chain.then(step);
        }, Promise.resolve())
        .catch(function (error) {
          record("uncaught error", false, String((error && error.message) || error));
        })
        .then(finish);
    }
  };

  document.addEventListener("DOMContentLoaded", function () {
    if (window.SpecTests) window.Spec.run(window.SpecTests);
  });
})();
