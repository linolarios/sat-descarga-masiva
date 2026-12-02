// M6-DESKTOP-P0 — surface scaling + pointer model (presentation only).
//
// P1.1 adds the rest of the pointer: the mouse, the boot focus, and an `Esc` that does
// what the footer promises. Everything here is *input*; no module in this file knows a
// command, a bridge method or a status message — it moves a selection and dispatches
// `menu:activate`, exactly as P0 shipped, so keyboard and mouse reach the application
// through one event and one path.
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

  // The window is live under the keyboard from the first frame: `#design-surface` is
  // the focus target (index.html gives it tabindex="0"), so nothing has to be clicked
  // first. No trap and no blur handler — a window that grabbed the focus and never let
  // go would be worse than one that never took it.
  if (surface && typeof surface.focus === "function") surface.focus();

  var current = 0;

  function keyOf(index) {
    return rows[index] ? rows[index].getAttribute("data-key") : null;
  }

  function paint() {
    rows.forEach(function (row, index) {
      row.classList.toggle("selected", index === current);
      row.querySelector(".ptr").textContent = index === current ? "\u25B6" : "";
    });
  }

  paint();

  function select(i) {
    var previous = current;
    current = (i + rows.length) % rows.length;
    paint();
    // Navigation is announced, never acted on: whoever owns the status line decides
    // whether a transient message is still worth reading.
    if (current !== previous) {
      document.dispatchEvent(
        new CustomEvent("menu:move", { detail: { key: keyOf(current), index: current } })
      );
    }
  }

  function activate() {
    // The single activation event. Keyboard, mouse and `Esc` all arrive here.
    document.dispatchEvent(new CustomEvent("menu:activate", { detail: { key: keyOf(current) } }));
  }

  document.addEventListener("keydown", function (e) {
    var k = e.key;
    // A screen owns the keyboard while it is open: it may use the key (moving a
    // selection, running, typing) or swallow it, but the menu behind a panel never acts
    // on a keypress the panel did not receive.
    if (window.SatScreens && window.SatScreens.isOpen()) {
      if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) {
        // The field's own handler answers; a bare `Esc` still has to leave the screen.
        return;
      }
      window.SatScreens.key(k);
      e.preventDefault();
      return;
    }
    if (k === "ArrowDown") { select(current + 1); e.preventDefault(); return; }
    if (k === "ArrowUp") { select(current - 1); e.preventDefault(); return; }
    if (k === "Enter") {
      if (!e.repeat) activate();
      e.preventDefault();
      return;
    }
    if (k === "Escape") {
      // The footer reads `Esc · Salir`, so Esc does what `S` does: move to the exit row
      // and request it. `S` carries no command — the adapter answers `exit` and the
      // window closes through the same shutdown handshake as before.
      var exit = rows.findIndex(function (row) { return row.getAttribute("data-key") === "S"; });
      if (exit >= 0) select(exit);
      if (!e.repeat) activate();
      e.preventDefault();
      return;
    }
    var upper = (k || "").toUpperCase();
    var idx = rows.findIndex(function (row) { return row.getAttribute("data-key") === upper; });
    if (idx >= 0) {
      select(idx);
      if (k === upper && !e.repeat) activate();
    }
  });

  // A click is a selection and an activation, in that order, through the same event a
  // keypress uses. Delegated on the list so the six rows need no listeners of their own.
  menu.addEventListener("click", function (event) {
    var row = event.target && event.target.closest ? event.target.closest(".row") : null;
    if (!row) return;
    var index = rows.indexOf(row);
    if (index < 0) return;
    if (surface && typeof surface.focus === "function") surface.focus();
    select(index);
    activate();
  });

  window.__menu = { select: select, get current() { return current; } };
})();
