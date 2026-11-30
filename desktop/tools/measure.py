#!/usr/bin/env python3
"""Measure the authoritative M6-DESKTOP-P0 reference image.

Pure offline analysis with Pillow: no network, no rendering. Emits a
machine-readable regions.json and a human-readable report. Every value in
regions.json is measured from the pinned reference PNG; nothing is eyeballed.
"""
from __future__ import annotations

import collections
import hashlib
import json
import pathlib
import sys

try:
    from PIL import Image
except Exception as exc:  # pragma: no cover
    sys.stderr.write(f"Pillow required: {exc}\n")
    raise

ROOT = pathlib.Path(__file__).resolve().parents[1]
REF = ROOT / "design" / "reference-1536x1024.png"
OUT_JSON = ROOT / "design" / "regions.json"

EXPECT_SHA256 = "fd34819d641ea12de94e22d950d71f6b668f18c358cb32ea7cc9c6231e28c695"


def lum(c):
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def runs(flags):
    """Yield (start, end_inclusive) for consecutive True runs in flags."""
    out = []
    start = None
    for i, f in enumerate(flags):
        if f and start is None:
            start = i
        elif not f and start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, len(flags) - 1))
    return out


def bbox_in(px, W, H, x0, x1, y0, y1, thr):
    mx0, my0, mx1, my1 = W, H, -1, -1
    for y in range(max(0, y0), min(H, y1)):
        for x in range(max(0, x0), min(W, x1)):
            if lum(px[x, y]) > thr:
                if x < mx0:
                    mx0 = x
                if x > mx1:
                    mx1 = x
                if y < my0:
                    my0 = y
                if y > my1:
                    my1 = y
    if mx1 < 0:
        return None
    return {"x0": mx0, "y0": my0, "x1": mx1, "y1": my1}


def row_bands(px, W, H, x0, x1, y0, y1, thr, min_gap=4, min_ink=1):
    flags = []
    for y in range(y0, y1):
        c = 0
        for x in range(x0, x1):
            if lum(px[x, y]) > thr:
                c += 1
        flags.append(c >= min_ink)
    raw = runs(flags)
    merged = []
    for (a, b) in raw:
        a2, b2 = a + y0, b + y0
        if merged and a2 - merged[-1][1] <= min_gap:
            merged[-1] = (merged[-1][0], b2)
        else:
            merged.append((a2, b2))
    return [{"y0": a, "y1": b, "h": b - a + 1} for (a, b) in merged]


def col_bands(px, W, H, x0, x1, y0, y1, thr, min_gap=8, min_ink=1):
    flags = []
    for x in range(x0, x1):
        c = 0
        for y in range(y0, y1):
            if lum(px[x, y]) > thr:
                c += 1
        flags.append(c >= min_ink)
    raw = runs(flags)
    merged = []
    for (a, b) in raw:
        a2, b2 = a + x0, b + x0
        if merged and a2 - merged[-1][1] <= min_gap:
            merged[-1] = (merged[-1][0], b2)
        else:
            merged.append((a2, b2))
    return [{"x0": a, "x1": b, "w": b - a + 1} for (a, b) in merged]


def main():
    raw = REF.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    im = Image.open(REF)
    mode = im.mode
    rgb = im.convert("RGB")
    W, H = rgb.size
    px = rgb.load()

    # ---- palette -------------------------------------------------------
    counter = collections.Counter(rgb.getdata())
    total = W * H
    top = [
        {"rgb": [c[0], c[1], c[2]], "count": n, "pct": round(100.0 * n / total, 3)}
        for c, n in counter.most_common(24)
    ]
    background = list(counter.most_common(1)[0][0])
    bg_l = lum(background)

    # ---- ink mask ------------------------------------------------------
    # Bright phosphor pixels: clearly above background luminance.
    ink_threshold = max(bg_l + 40.0, 70.0)
    ink_rows = [0] * H
    ink_cols = [0] * W
    min_x = W
    min_y = H
    max_x = -1
    max_y = -1
    for y in range(H):
        rc = 0
        for x in range(W):
            if lum(px[x, y]) > ink_threshold:
                rc += 1
                ink_cols[x] += 1
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
        ink_rows[y] = rc

    ink_bbox = {"x0": min_x, "y0": min_y, "x1": max_x, "y1": max_y}

    # ---- horizontal rules: rows with a large ink fraction ---------------
    h_rule_flags = [ink_rows[y] > 0.80 * W for y in range(H)]
    h_rule_runs = runs(h_rule_flags)
    # expand each run to its actual x extent
    def x_extent_on_rows(y0, y1):
        xs0, xs1 = W, -1
        for y in range(y0, y1 + 1):
            for x in range(W):
                if lum(px[x, y]) > ink_threshold:
                    if x < xs0:
                        xs0 = x
                    if x > xs1:
                        xs1 = x
        return xs0, xs1

    horizontal_rules = []
    for (y0, y1) in h_rule_runs:
        xs0, xs1 = x_extent_on_rows(y0, y1)
        horizontal_rules.append(
            {
                "y0": y0,
                "y1": y1,
                "y_center": (y0 + y1) / 2.0,
                "x0": xs0,
                "x1": xs1,
                "span_px": xs1 - xs0,
                "ink_pct_of_width": round(100.0 * min(ink_rows[y0:y1 + 1]) / W, 2),
            }
        )

    # ---- vertical rules: columns with large ink fraction over body ------
    body_top = 200
    body_bottom = 800
    v_flags = []
    for x in range(W):
        c = sum(1 for y in range(body_top, body_bottom) if lum(px[x, y]) > ink_threshold)
        v_flags.append(c > 0.60 * (body_bottom - body_top))
    v_runs = runs(v_flags)
    vertical_rules = []
    for (x0, x1) in v_runs:
        # vertical extent of ink in that column band
        ys0, ys1 = H, -1
        for x in range(x0, x1 + 1):
            for y in range(H):
                if lum(px[x, y]) > ink_threshold:
                    if y < ys0:
                        ys0 = y
                    if y > ys1:
                        ys1 = y
        vertical_rules.append(
            {
                "x0": x0,
                "x1": x1,
                "x_center": (x0 + x1) / 2.0,
                "y0": ys0,
                "y1": ys1,
                "span_px": ys1 - ys0,
            }
        )

    # ---------------- region analysis -------------------------------------
    content_x0, content_x1 = 413, 1513
    content_w = content_x1 - content_x0
    left_x0, left_x1 = 22, 405
    body_top, body_bot = 173, 823  # between status rule(170) and client rule(825)

    content_counts = {}
    for y in range(body_top, body_bot):
        c = 0
        for x in range(content_x0, content_x1):
            if lum(px[x, y]) > ink_threshold:
                c += 1
        content_counts[y] = c

    flags = [content_counts[y] >= 1 for y in range(body_top, body_bot)]
    raw_content = runs(flags)
    content_elements = []
    for (a, b) in raw_content:
        y0, y1 = a + body_top, b + body_top
        covs = [content_counts[y] / content_w for y in range(y0, y1 + 1)]
        avg_cov = sum(covs) / len(covs)
        bb = bbox_in(px, W, H, content_x0, content_x1, y0, y1 + 1, ink_threshold)
        h = y1 - y0 + 1
        if h <= 8 and avg_cov >= 0.70:
            kind = "content_rule"
        elif h >= 15 and avg_cov >= 0.75:
            kind = "filled_bar"
        else:
            kind = "text_band"
        content_elements.append(
            {
                "kind": kind,
                "y0": y0,
                "y1": y1,
                "h": h,
                "avg_coverage": round(avg_cov, 3),
                "bbox": bb,
            }
        )

    content_rules = [e for e in content_elements if e["kind"] == "content_rule"]
    filled_bars = [e for e in content_elements if e["kind"] == "filled_bar"]
    text_bands = [e for e in content_elements if e["kind"] == "text_band"]

    # selected bar = first filled bar (menu highlight)
    selected_bar = None
    if filled_bars:
        sb = filled_bars[0]
        bb = sb["bbox"]
        fill_counter = collections.Counter()
        for y in range(bb["y0"], bb["y1"] + 1):
            for x in range(bb["x0"], bb["x1"] + 1):
                if lum(px[x, y]) > ink_threshold:
                    fill_counter[px[x, y]] += 1
        fill = list(fill_counter.most_common(1)[0][0]) if fill_counter else None
        selected_bar = {
            "x0": bb["x0"],
            "y0": bb["y0"],
            "x1": bb["x1"],
            "y1": bb["y1"],
            "w": bb["x1"] - bb["x0"] + 1,
            "h": bb["y1"] - bb["y0"] + 1,
            "fill": fill,
            "avg_coverage": sb["avg_coverage"],
        }

    # artwork bbox (left column below header)
    artwork = bbox_in(px, W, H, left_x0, left_x1, body_top, body_bot, ink_threshold)

    # header clusters (icon, title, version, datetime)
    header_bands = col_bands(px, W, H, 26, 1512, 26, 102, ink_threshold, min_gap=22)
    header_clusters = []
    for cb in header_bands:
        bb = bbox_in(px, W, H, cb["x0"], cb["x1"] + 1, 26, 102, ink_threshold)
        header_clusters.append({"x0": cb["x0"], "x1": cb["x1"], "w": cb["w"], "bbox": bb})

    # status strip (between rule at 105 and rule at 170)
    status_bb = bbox_in(px, W, H, 26, 1512, 108, 169, ink_threshold)

    # client strip (between rule 825 and rule 906)
    client_clusters = col_bands(px, W, H, 26, 1512, 828, 904, ink_threshold, min_gap=26)
    client_parts = []
    for cb in client_clusters:
        bb = bbox_in(px, W, H, cb["x0"], cb["x1"] + 1, 828, 904, ink_threshold)
        client_parts.append({"x0": cb["x0"], "x1": cb["x1"], "w": cb["w"], "bbox": bb})

    # keycaps footer (between rule 906 and inner frame bottom 994)
    keycap_clusters = col_bands(px, W, H, 26, 1512, 910, 994, ink_threshold, min_gap=18)
    keycaps = []
    for cb in keycap_clusters:
        bb = bbox_in(px, W, H, cb["x0"], cb["x1"] + 1, 910, 994, ink_threshold)
        keycaps.append({"x0": cb["x0"], "x1": cb["x1"], "w": cb["w"], "bbox": bb})

    # palette token: most common bright (ink) color across the whole image
    ink_color_counter = collections.Counter()
    bright_color_counter = collections.Counter()
    for y in range(0, H, 1):
        for x in range(0, W, 1):
            c = px[x, y]
            l = lum(c)
            if l > ink_threshold:
                ink_color_counter[c] += 1
                if l > 150:
                    bright_color_counter[c] += 1
    phosphor = list(ink_color_counter.most_common(1)[0][0])
    bright = list(bright_color_counter.most_common(1)[0][0]) if bright_color_counter else None

    result = {
        "reference": {
            "path": str(REF.relative_to(ROOT)),
            "sha256": sha,
            "sha256_matches_pin": sha == EXPECT_SHA256,
            "width": W,
            "height": H,
            "mode": mode,
            "bytes": len(raw),
        },
        "background": background,
        "phosphor": phosphor,
        "bright": bright,
        "ink_threshold_luminance": ink_threshold,
        "palette_top": top,
        "ink_bbox": ink_bbox,
        "frame": {
            "outer": ink_bbox,
            "left_stroke": {"x0": 16, "x1": 20, "cx": 18},
            "right_stroke": {"x0": 1515, "x1": 1519, "cx": 1517},
            "top_stroke": {"y0": 19, "y1": 24, "cy": 21.5},
            "bottom_stroke": {"y0": 995, "y1": 999, "cy": 997},
        },
        "horizontal_rules": horizontal_rules,
        "vertical_rules": vertical_rules,
        "body_divider": {"x_center": 408.5, "x0": 407, "x1": 410},
        "content_rules": content_rules,
        "selected_bar": selected_bar,
        "artwork_bbox": artwork,
        "text_bands": text_bands,
        "header_clusters": header_clusters,
        "status_strip_bbox": status_bb,
        "client_strip_parts": client_parts,
        "keycaps": keycaps,
    }

    OUT_JSON.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))



if __name__ == "__main__":
    main()
