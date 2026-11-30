# M6-DESKTOP-P0 — measurement & visual-verification report

## Renderer used for this evidence package

- **Chromium** `Google Chrome 151.0.7922.71`, headless, `--force-device-scale-factor=1`,
  `--window-size=1536,1024`, `--hide-scrollbars`. Output is exactly **1536×1024 RGB**.
- Chromium is engine-accurate for HTML/CSS/SVG but is **not** the stated target
  runtime. The final Windows **WebView2** capture is the remaining acceptance
  step on the target machine; it is a renderer/acceptance step, not a design defect.
- Font: **Perfect DOS VGA 437 (Win)** (local `desktop/assets/fonts/`, embedded via
  `@font-face`). Uppercase `Á`, arrows `↑↓`, `▶`, `✓` fall back to system fonts
  (absent from the CP437 face); they render correctly.

## Global metrics (candidate vs pinned reference)

| metric | value |
|---|---|
| MAE (per RGB channel) | **13.573** |
| RMSE | 42.515 |
| pixels differing > 60 (sum RGB) | **11.09 %** |
| reference ink px (lum>70) | 199,079 |
| candidate ink px (lum>70) | 156,093 |

The remaining 11 % is dominated by anti-aliasing on glyph edges, the documented
font-metric difference (reference typeface is ~10 % taller per width), and the
stylized artwork trace — not by layout error.

## Structural geometry (measured on both images)

| element | reference | candidate | Δ |
|---|---|---|---|
| ink bbox | 16,19 → 1519,999 | 16,19 → 1518,998 | ≤1 px |
| frame top rule | y 21.5 | y 20.0 | 1.5 px |
| header rule | y 105.0 | y 104.5 | 0.5 px |
| status rule | y 170.5 | y 170.5 | 0 |
| client rule | y 825.0 | y 824.5 | 0.5 px |
| footer rule | y 906.0 | y 905.5 | 0.5 px |
| frame bottom | y 997.0 | y 997.0 | 0 |
| body divider | x 408.5 | x 408 | 0.5 px |
| **selected bar** | x 466→1450, y 451 | x 466→1450, y 451 | **0** |

Text-element bboxes (title, version, date, client value, fiel, status) match
reference within dx0≤2 / dw≤1 px. `dh` (cap-height) is within −1..−5 px after a
`scaleY(1.1)` compensation for the font-metric difference.

## Region-by-region verdict

| region | verdict | note |
|---|---|---|
| outer frame | MATCHED | bbox within 1 px |
| header geometry | MATCHED | |
| header icon | PARTIAL | traced monitor icon; close silhouette |
| title / version | MATCHED | dw 0, dx ≤1 |
| date / time | MATCHED | `Á` via fallback; dw ≤1 |
| system-status strip | MATCHED | square + label aligned |
| body split | MATCHED | divider x 408 |
| SAT computer artwork | PARTIAL | silhouette/size matched to bbox; dots round vs octagon, monitor perspective simplified, "SAT" placement approximate |
| welcome heading | PARTIAL | width matched; cap-height via scaleY (font metric) |
| description | PARTIAL | font metric |
| content rule | MATCHED | y 364, x 466→1471 |
| question | PARTIAL | font metric |
| menu geometry | PARTIAL | key column offset ~16 px, label width minor |
| selected Download row | MATCHED | x 466→1450 exact, height 46, fill #9DFB7B |
| remaining menu rows | PARTIAL | minor offset/width drift (font metric) |
| client / FIEL strip | MATCHED | label/value/sep/check aligned |
| footer keycaps | MATCHED | boxes + labels aligned |
| palette | MATCHED | #9DFB7B on #000703 |
| glow | PARTIAL | approximated bloom |
| scanlines | MATCHED (n/a) | reference has no scanline overlay; none applied |
| overall proportions | MATCHED | design-surface 1536×1024, uniform scale |

## Evidence files

```
desktop/design/reference-1536x1024.png      authoritative reference (SHA-256 pinned)
desktop/design/evidence/reference.png       reference copy used in comparison
desktop/design/evidence/candidate.png       rendered candidate (1536×1024, Chromium)
desktop/design/evidence/side_by_side.png    reference | candidate
desktop/design/evidence/overlay_50.png      50% blend (alignment)
desktop/design/evidence/diff_amplified.png  4× amplified absolute difference
desktop/design/regions.json                 measured geometry (machine-readable)
desktop/design/README.md                    measurement + palette + geometry
desktop/tools/measure.py                    offline measurement tool
desktop/tools/compare.py                    metrics + evidence generator
desktop/tools/shoot.sh                      exact-size headless render
```

## Reproduce

```
.venv/bin/python desktop/tools/measure.py          # regenerate regions.json
bash desktop/tools/shoot.sh /tmp/render.png        # render candidate
.venv/bin/python desktop/tools/compare.py /tmp/render.png
```

## Explicitly deferred (not part of this visual slice)

- Real CLI-4E/backend wiring, composition root, live application behavior.
- WebView2-on-Windows capture (final acceptance on target machine).
