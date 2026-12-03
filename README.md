# sat-descarga-masiva

Hexagonal Python client for the SAT (Mexico) **Descarga Masiva** SOAP service:
**Autenticación → Solicitud → Verificación → Descarga** (CFDI + Retenciones).

> ⚠️ Handles your **e.firma (FIEL)** — never commit a `.cer`/`.key`/password (see `.gitignore`, `AGENT.md` §6).

## Quickstart
```bash
make setup && source .venv/bin/activate
make hooks
make check     # ruff + mypy(strict) + unit tests -> green
```

- **`AGENT.md`** — TDD-first operating guide + build order (architecture: §4; accounting: §8; testing: §12).
- **`docs/`** — working notes (`velocity.md`); drop the SAT metadata sample here to unblock M3's metadata producer.

Layers: `domain ← application (ports/policies/use_cases) ← infrastructure`, thin `facade`.
Dependency rule: no SAT/SOAP/XML/HTTP/crypto outside `infrastructure`.

## Period reports (M4 Excel, M5 DIOT)

After accounting, the Process flow produces the period's two reports as stages of the same
run, so `[P]` and the CLI report them like any other stage:

- **`export`** — `/output/<Cliente>_<AAAAMM>.xlsx`, the nine-sheet workbook of AGENT.md
  §11 M4 (`CFDIs_Raw, Asientos, Auxiliar_Clientes, Auxiliar_Proveedores, Resumen_IVA,
  Catalogo_Sin_Asiento, Requiere_Revision, Reconciliacion, Politicas_Aplicadas`). Only
  `POSTED` entries feed the sub-ledgers and the IVA summary (§8/ledger-fact-invariant); a
  refused or skipped entry is printed in `Asientos` with its state and in
  `Requiere_Revision`. `Reconciliacion` states in words what it cannot compute — the
  opening-balance identities need an `OpeningBalanceProvider` and bank reconciliation is
  out of scope (§8/§8a).
- **`diot`** — `/output/<Cliente>_DIOT_<AAAAMM>.txt`, a **draft** built from the ledger's
  `RECIBIDO` facts (§9) and gated by a versioned `DiotLayoutProfile`. The shipped profile
  (`diot/profiles/diot_2025.py`) is transcribed from the SAT instructive *"Instructivo para el
  armado del archivo de carga masiva"* (Enero 2025, section 3): 54 fields, UTF-8, `|`-delimited,
  whole pesos, one row per declared third party. It emits a file only when every value is
  representable; otherwise it reports the refusal codes and writes nothing. The obligation comes
  from the persisted `ContributorProfile`, never from the layout, and an obligated month with no
  reportable operations is reported as `no_operations` — "sin operaciones" is declared on the SAT
  platform, so no zero row and no zero-byte file is invented. Rounding, the line terminator and
  the `tipo_operacion_nacional` default are recorded implementation decisions in that profile's
  docstring; platform acceptance is external validation that has not been performed.

```bash
# the reports, in tests
.venv/bin/pytest tests/unit/test_m4_export_projection.py tests/unit/test_m5_diot_projection.py
.venv/bin/pytest tests/integration_offline/test_tier2_reports_chain.py
```

## Desktop surface (M6-DESKTOP-P2)

A second presentation surface over the same ports: a retro terminal-style window
(`desktop/index.html`) driven by `application/ports/desktop.py`. The menu runs the real
use cases; only the external boundaries (the SAT gateway, the sleeper, the credential
source) are doubled. The header, too, is real: it names the taxpayer the installation
holds and reports its certificate, and says so when there is neither.

```bash
# one-time: the desktop extra (pywebview); GTK/WebKit come from the system
.venv/bin/uv sync --extra desktop

# native window (Linux/GTK; Windows gets WebView2 via platform_backend.select_backend)
# SAT_DESCARGA_DATA_ROOT names the installation whose clients and certificates the
# header reports (§7); unset, it reports that no taxpayer is configured.
PYTHONPATH=/usr/lib/python3/dist-packages \
  .venv/bin/python -m sat_descarga_masiva.composition.desktop

# loopback dev server: the same staged page over http://127.0.0.1:<port>/
.venv/bin/python -m sat_descarga_masiva.composition.desktop --dev-server

# the P0 design with fabricated facts, announced on stderr — tests and design work only
.venv/bin/python -m sat_descarga_masiva.composition.desktop --demo

# the browser specs (readiness races, transport isolation, rendering,
# state feedback, the exit chain)
bash desktop/test/run_browser_tests.sh

# the native smoke tier (needs a display; excluded from `make check`)
PYTHONPATH=/usr/lib/python3/dist-packages make desktop-smoke
```

Structure: `desktop/` is the *design* directory (`design/` reference + evidence,
`tools/` capture scripts, `test/` browser specs). The runtime is an **allowlist** of
ten files staged into a temporary root (`desktop.runtime_assets`), so no design
artifact is ever reachable from a window. `make check` runs the desktop tests with no
GUI: the adapter is stdlib-only and the toolkit is imported where it is used.

M6-DESKTOP-UI adds the five screens (`desktop/screens.js`) and the one clock
(`desktop/clock.js`, the only shipped script that may read the time). A screen opens on
the menu's `deferred` answer, reads itself through `screen_query`, runs its one action
through `screen_action` and polls `get_progress` while the operation is live — so what a
panel shows is what the use case reported, never a value the page composed.

The surface speaks one language: Spanish, es-MX, accents included. The wire carries facts
and short codes (`assets_unavailable`, `onboarding`, `parsed`); the words a person reads
are the page's, from the tables in `screens.js`/`render.js`, and an internal identifier is
never painted (`tests/integration_offline/test_desktop_localization.py` reads the rendered
text of every screen to hold that).

`Esc` dismisses the topmost layer and nothing else: a record detail goes back to its list,
a panel closes back onto the menu, and at the menu — where there is nothing above — the key
only returns the focus. Leaving the application is the `S` row, by key or by click, through
the one shutdown handshake; the footer's third keycap reads `Esc · Volver` accordingly
(`tests/integration_offline/test_desktop_escape_layers.py`).

The Process flow keeps what it read (the constancia, the raw package, the extracted XML) in
a directory the launch owns: `SourceWorkspace` creates it, the provider attaches it, and the
composition root closes it in a `finally` — so a window that closes, and a window that
raises, both give it back. A directory a caller supplied is left alone, and cleanup waits
for an operation still in flight rather than deleting a package mid-read.

P1.1 also pins the states that are *not* the happy path — `candidate_notready.png`,
`candidate_noclient.png` and `candidate_deferred.png` in `desktop/design/evidence/` — and
gates them with the same thresholds as `candidate.png`
(`tests/integration_offline/test_desktop_browser_states.py`). They are only rewritten on
purpose, with `SAT_UPDATE_REFERENCES=1`, so an ordinary run cannot accept a drift.
