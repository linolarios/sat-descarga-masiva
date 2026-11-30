# M6-DESKTOP-P0 — design reference & measurements

## Authoritative reference

| field | value |
|---|---|
| file | `desktop/design/reference-1536x1024.png` |
| source | `SAT-CFDI Contabilidad_ Menú Retro Terminal(4).png` |
| dimensions | 1536 × 1024 |
| bytes | 1,568,010 |
| MD5 | `e99563e83d9d8658b0acbf215b96746f` |
| **SHA-256** | `fd34819d641ea12de94e22d950d71f6b668f18c358cb32ea7cc9c6231e28c695` |

The PNG is **design/test evidence only**. It must never become a runtime
background or shipped UI asset. `desktop/tools/measure.py` refuses to run if the
on-disk SHA-256 does not match the pin above.

## Coordinate system

Canonical design surface: **1536 × 1024** px (`#design-surface`). The whole
surface is uniformly scaled to the viewport:

```
scale = min(viewportWidth / 1536, viewportHeight / 1024)
```

## Measured palette (median / mode of ink pixels)

| token | value | where |
|---|---|---|
| background | `#000703` (0,7,3) | full surface |
| phosphor | `#9DFB7B` (~158,251,123) | text, frame, rules, highlight fill |
| phosphor-soft | `#B0F690` (~176,246,144) | thin rules / brighter body strokes (AA) |
| selected glyph | `#000703` | dark glyphs on the highlighted row |

The design is essentially one phosphor green on near-black; the slight
per-region variation is anti-aliasing on thin strokes, not a second hue.

## Measured geometry (all values in canonical 1536×1024 px)

### Outer frame
- outer bbox: `x 16 → 1519`, `y 19 → 999`
- left stroke `x 16–20` (cx 18), right stroke `x 1515–1519` (cx 1517)
- top stroke `y 19–24` (cy 21.5), bottom stroke `y 995–999` (cy 997)
- stroke width ≈ 5 px; inner content ≈ `x 21–1514`, `y 25–994`

### Full-width horizontal rules (span ≈ 1503 px)
| cy | y0–y1 |
|---|---|
| 21.5 | frame top |
| 105 | header rule |
| 170.5 | system-status rule |
| 825 | client-strip rule |
| 906 | footer rule |
| 997 | frame bottom |

### Vertical divider (body split)
- `x 407–410`, centre **408.5**, spanning the body

### Content column (right of divider)
- left edge ≈ **466**, right edge ≈ **1471** (content rule bbox `x 466→1471`)
- content rule (description divider): `y 364–367`, `x 466→1471`

### Selected menu bar (Download, selected at load)
- bbox `x 466 → 1451`, `y 451 → 496`
- size **986 × 46**, fill `#9DFB7B`, glyphs `#000703`
- avg horizontal coverage 0.827 (filled rectangle)

### Text bands (content column)
| element | y0–y1 | x0–x1 |
|---|---|---|
| welcome heading | 208–260 | 475–1174 |
| description line 1 | 275–306 | 471–1342 |
| description line 2 | 312–337 | 472–1012 |
| question | 389–422 | 470–946 |
| menu row 2 | 512–544 | 556–991 |
| menu row 3 | 562–594 | 556–1032 |
| menu row 4 | 612–643 | 556–1017 |
| menu row 5 | 663–695 | 556–940 |
| menu row 6 | 714–744 | 556–781 |

Menu pitch ≈ **50 px**; row text height ≈ 32–33 px; six rows total
(`D` selected + `P H V C S`).

### Left column / SAT computer artwork
- artwork bbox `x 86 → 353`, `y 327 → 580` (≈ 267 × 253)

### Header (y 26–102)
| cluster | x0–x1 | y0–y1 |
|---|---|---|
| monitor icon | 59–123 | 36–92 |
| title `SAT-CFDI CONTABILIDAD` | 177–696 | 47–76 |
| separator `\|` | 749–752 | 45–85 |
| version `v1.0.0` | 796–904 | 52–76 |
| date | 1074–1350 | 46–76 |
| time | 1392–1480 | 53–76 |

### System-status strip (y 108–169)
- `■ SISTEMA LISTO` bbox `x 53 → 343`, `y 125 → 150`

### Client / FIEL strip (ink y 849–873; separator tall to y 844–885)
| part | x0–x1 |
|---|---|
| `Cliente:` label | 65–205 |
| `ACME SA DE CV` value | 239–500 |
| `\|` separator | 1035–1038 |
| `FIEL:` | 1097–1180 |
| `LISTA` | 1215–1311 |
| `✓` | 1343–1370 |

### Footer keycaps (ink y 931–967 for boxes, 938–959 for labels)
| part | x0–x1 | box? |
|---|---|---|
| `↑↓` keycap | 63–125 | yes |
| `Mover` | 153–231 | label |
| `Enter` keycap | 299–400 | yes |
| `Seleccionar` | 428–602 | label |
| `Esc` keycap | 696–766 | yes |
| `Salir` | 798–875 | label |

## Reproduce

```
.venv/bin/python desktop/tools/measure.py        # -> design/regions.json
.venv/bin/python desktop/tools/probe_colors.py   # colour tokens
```
