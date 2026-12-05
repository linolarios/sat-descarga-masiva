#!/bin/bash
# M6-DESKTOP-P1 — the browser specs, run in the real renderer the window uses.
#
# Each page writes PASS/FAIL lines into its own DOM and sets data-result on <html>;
# this runner dumps the DOM and reads that attribute. A page that never finishes
# leaves no marker, which is a failure here — silence is not a pass.
#
# No server is needed: the pages load the packaged runtime from
# ../../src/sat_descarga_masiva/desktop/_assets/ and supply their own transport doubles
# (desktop/test/fake-bridge.js).
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
CHROME=${CHROME:-google-chrome}
PAGES=(
  bridge_spec_ready_api_first.html
  bridge_spec_ready_event_after.html
  bridge_spec_ready_timeout.html
  bridge_spec_modes.html
  bridge_spec_static.html
  bridge_spec_exit.html
  bridge_spec_render.html
  bridge_spec_feedback.html
  clock_spec_none.html
  clock_spec_frozen.html
  clock_spec_live.html
  screen_spec.html
  escape_spec.html
)
status=0
for page in "${PAGES[@]}"; do
  dom=$("$CHROME" \
    --headless=new \
    --disable-gpu \
    --no-first-run \
    --hide-scrollbars \
    --virtual-time-budget=8000 \
    --dump-dom \
    "file://$ROOT/test/$page" 2>/dev/null)
  if printf '%s' "$dom" | grep -q 'data-result="pass"'; then
    summary=$(printf '%s' "$dom" | grep -o 'PASS [0-9]* checks' | head -1)
    echo "PASS $page ($summary)"
  else
    echo "FAIL $page"
    printf '%s\n' "$dom" | grep -E 'FAIL |data-result=' | head -10
    status=1
  fi
done
exit $status
