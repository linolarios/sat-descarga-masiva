// M6-DESKTOP-UI (B8) — the header stamp, and the only clock in the surface.
//
// P0 shipped the date and the time as static text and forbade every script from
// naming `Date`. That was right for a design mock and wrong for a window: a person who
// leaves the application open should see the real minute. The rule is not lifted, it is
// *localized* — this module is the one place allowed to read the time, and a boundary
// test fails if any other shipped script does.
//
// Three modes, and the launcher chooses (`runtime_assets.TransportConfig`):
//
//   none   → the `file://` snapshot. No DOM write, no timer: the P0 frame is markup,
//            and a static snapshot that repainted itself would stop being the design.
//   frozen → the pinned design instant (SÁB 28 NOV 2026 / 10:24), which is what every
//            browser gate photographs, so the gates cannot drift with the calendar.
//   live   → the local wall clock, re-armed with a *chained* `setTimeout` to the next
//            minute boundary. A repeating interval timer would drift and would keep
//            firing while the window is hidden; a chain that re-measures each time cannot.
//
// The es-MX words are a table rather than the locale APIs: a process's locale is not a
// promise this application can keep (the shell, the container and the test harness all
// disagree), and a locale call inside a renderer is a dependency nobody declared.
//
// Every write is skipped when it would not change the node — the same rule `render.js`
// keeps — so a frozen clock repaints the markup with byte-identical strings.
(function () {
  "use strict";

  var DAYS = ["DOM", "LUN", "MAR", "MIÉ", "JUE", "VIE", "SÁB"];
  var MONTHS = ["ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC"];

  var NONE = "none";
  var FROZEN = "frozen";
  var LIVE = "live";

  var MINUTE_MS = 60000;

  var config = window.__SAT_CLOCK__ || { mode: NONE };
  var dateNode = document.querySelector(".hdr-date");
  var timeNode = document.querySelector(".hdr-time");

  function pad(value) {
    return value < 10 ? "0" + value : String(value);
  }

  function dateText(moment) {
    return (
      DAYS[moment.getDay()] +
      " " +
      pad(moment.getDate()) +
      " " +
      MONTHS[moment.getMonth()] +
      " " +
      moment.getFullYear()
    );
  }

  function timeText(moment) {
    return pad(moment.getHours()) + ":" + pad(moment.getMinutes());
  }

  function text(node, value) {
    if (node && node.textContent !== value) node.textContent = value;
  }

  function show(moment) {
    text(dateNode, dateText(moment));
    text(timeNode, timeText(moment));
  }

  //: Milliseconds to the top of the next minute. Re-measured on every tick, which is
  //: what keeps a sleeping laptop from waking up into a stale minute.
  function untilNextMinute(moment) {
    return MINUTE_MS - (moment.getSeconds() * 1000 + moment.getMilliseconds());
  }

  function arm(moment) {
    setTimeout(function () {
      var now = new Date();
      show(now);
      arm(now);
    }, untilNextMinute(moment));
  }

  //: A frozen instant is only usable when the launcher wrote all six numbers; anything
  //: else would paint `NaN` onto the design, so the markup is left alone instead.
  function frozenInstant() {
    var fields = ["year", "month", "day", "hour", "minute"];
    for (var i = 0; i < fields.length; i += 1) {
      if (typeof config[fields[i]] !== "number" || !isFinite(config[fields[i]])) return null;
    }
    return new Date(config.year, config.month - 1, config.day, config.hour, config.minute);
  }

  function boot() {
    if (config.mode === FROZEN) {
      var instant = frozenInstant();
      if (instant !== null) show(instant);
      return;
    }
    if (config.mode !== LIVE) return; // "none": no timer of any kind
    var now = new Date();
    show(now);
    arm(now);
  }

  window.SatClock = { mode: config.mode, show: show };
  boot();
})();
