#!/bin/bash
# Render the candidate at exactly 1536x1024 via headless Chrome.
set -e
ROOT=/home/linux/Documents/Dev/sat-descarga-masiva
OUT=${1:-/tmp/render.png}
google-chrome \
  --headless=new \
  --hide-scrollbars \
  --force-device-scale-factor=1 \
  --window-size=1536,1024 \
  --default-background-color=00000000 \
  --run-all-compositor-stages-before-draw \
  --virtual-time-budget=3000 \
  --screenshot="$OUT" \
  "file://$ROOT/src/sat_descarga_masiva/desktop/_assets/index.html" > /tmp/shoot_log.txt 2>&1
echo "shoot_exit=$?" >> /tmp/shoot_log.txt
.venv/bin/python - "$OUT" <<'PY' >> /tmp/shoot_log.txt 2>&1
import sys
from PIL import Image
im = Image.open(sys.argv[1])
print("render_size", im.size, im.mode)
PY
