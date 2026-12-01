#!/usr/bin/env python3
"""Sample colour tokens from specific reference regions (median of ink pixels)."""

from __future__ import annotations

import collections
import json
import pathlib
import statistics

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
REF = ROOT / "design" / "reference-1536x1024.png"


def lum(c):
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def main():
    rgb = Image.open(REF).convert("RGB")
    px = rgb.load()

    def median_ink(x0, x1, y0, y1, thr=70.0):
        rs, gs, bs = [], [], []
        for y in range(y0, y1):
            for x in range(x0, x1):
                c = px[x, y]
                if lum(c) > thr:
                    rs.append(c[0])
                    gs.append(c[1])
                    bs.append(c[2])
        if not rs:
            return None
        return {
            "median": [
                int(statistics.median(rs)),
                int(statistics.median(gs)),
                int(statistics.median(bs)),
            ],
            "mode": list(collections.Counter(zip(rs, gs, bs)).most_common(1)[0][0]),
            "n": len(rs),
        }

    def median_dark(x0, x1, y0, y1, thr=40.0):
        rs, gs, bs = [], [], []
        for y in range(y0, y1):
            for x in range(x0, x1):
                c = px[x, y]
                if lum(c) < thr:
                    rs.append(c[0])
                    gs.append(c[1])
                    bs.append(c[2])
        if not rs:
            return None
        return {
            "median": [
                int(statistics.median(rs)),
                int(statistics.median(gs)),
                int(statistics.median(bs)),
            ]
        }

    out = {
        "frame_stroke": median_ink(200, 1300, 20, 24),
        "content_rule": median_ink(500, 1400, 364, 367),
        "welcome_text": median_ink(475, 1174, 208, 260),
        "description_text": median_ink(471, 1342, 275, 306),
        "question_text": median_ink(470, 946, 389, 422),
        "menu_unselected_text": median_ink(556, 991, 512, 544),
        "title_text": median_ink(177, 696, 47, 76),
        "system_status_text": median_ink(53, 343, 125, 150),
        "selected_fill": median_ink(600, 1400, 465, 485),
        "selected_dark_glyph": median_dark(500, 1440, 460, 490),
        "client_value_text": median_ink(239, 500, 849, 874),
        "keycap_box_text": median_ink(63, 125, 931, 967),
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
