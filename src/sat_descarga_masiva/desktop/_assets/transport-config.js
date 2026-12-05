// M6-DESKTOP-P1 — transport selector.
//
// This is the one file the launcher rewrites: the native host stages
// `{mode:"pywebview"}`, the loopback dev server stages `{mode:"http", base, token}`
// with a per-launch token, and this copy — the one in the repo — is `{mode:"none"}`
// so the page can be opened straight from disk for design work.
//
// bridge.js reads it once and never guesses: an explicit mode, no fallback.
window.__SAT_TRANSPORT__ = {"mode": "none"};
