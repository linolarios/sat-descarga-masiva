// M6-DESKTOP-P0 — surface scaling + keyboard menu model (presentation only).
(function () {
  "use strict";

  var surface = document.getElementById("design-surface");
  var menu = document.getElementById("menu");
  var rows = Array.prototype.slice.call(menu.querySelectorAll(".row"));

  function fit() {
    var s = Math.min(window.innerWidth / 1536, window.innerHeight / 1024);
    surface.style.transform = "scale(" + s + ")";
  }
  window.addEventListener("resize", fit);
  fit();

  var current = 0;
  rows.forEach(function (r, i) {
    r.querySelector(".ptr").textContent = i === current ? "\u25B6" : "";
  });

  function select(i) {
    current = (i + rows.length) % rows.length;
    rows.forEach(function (r, idx) {
      r.classList.toggle("selected", idx === current);
      r.querySelector(".ptr").textContent = idx === current ? "\u25B6" : "";
    });
  }

  function activate() {
    // Presentation-only; real workflows are wired by the application layer.
    var key = rows[current].getAttribute("data-key");
    document.dispatchEvent(new CustomEvent("menu:activate", { detail: { key: key } }));
  }

  document.addEventListener("keydown", function (e) {
    var k = e.key;
    if (k === "ArrowDown") { select(current + 1); e.preventDefault(); return; }
    if (k === "ArrowUp") { select(current - 1); e.preventDefault(); return; }
    if (k === "Enter") { activate(); e.preventDefault(); return; }
    if (k === "Escape") {
      var s = rows.findIndex(function (r) { return r.getAttribute("data-key") === "S"; });
      if (s >= 0) { select(s); }
      return;
    }
    var upper = (k || "").toUpperCase();
    var idx = rows.findIndex(function (r) { return r.getAttribute("data-key") === upper; });
    if (idx >= 0) { select(idx); if (k === upper) { activate(); } }
  });

  window.__menu = { select: select, get current() { return current; } };
})();
