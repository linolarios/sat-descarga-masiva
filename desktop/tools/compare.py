#!/usr/bin/env python3
"""Compare candidate render against the pinned reference. Emits evidence + metrics."""

from __future__ import annotations

import json
import pathlib
import sys

from PIL import Image, ImageChops, ImageDraw

ROOT = pathlib.Path(__file__).resolve().parents[1]
REF = ROOT / "design" / "reference-1536x1024.png"
EV = pathlib.Path("/tmp/evidence")
EV.mkdir(exist_ok=True)


def lum(c):
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def runs(flags):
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


def geometry(im):
    rgb = im.convert("RGB")
    W, H = rgb.size
    px = rgb.load()
    thr = 70.0
    # ink bbox
    minx, miny, maxx, maxy = W, H, -1, -1
    for y in range(H):
        for x in range(W):
            if lum(px[x, y]) > thr:
                if x < minx:
                    minx = x
                if x > maxx:
                    maxx = x
                if y < miny:
                    miny = y
                if y > maxy:
                    maxy = y
    # horizontal rules (full width)
    rowc = [0] * H
    for y in range(H):
        c = 0
        for x in range(W):
            if lum(px[x, y]) > thr:
                c += 1
        rowc[y] = c
    hr = [((a + b) / 2.0) for (a, b) in runs([rowc[y] > 0.80 * W for y in range(H)])]
    # content column selected bar: bright filled rows in content region
    cx0, cx1 = 413, 1513
    sel = None
    body = range(173, 823)
    flags = []
    for y in body:
        c = sum(1 for x in range(cx0, cx1) if lum(px[x, y]) > thr)
        flags.append(c / (cx1 - cx0) >= 0.75)
    for a, b in runs(flags):
        y0, y1 = a + 173, b + 173
        if y1 - y0 + 1 >= 15:
            xs = [x for yy in range(y0, y1 + 1) for x in range(cx0, cx1) if lum(px[x, yy]) > thr]
            if xs:
                sel = {"x0": min(xs), "x1": max(xs), "y0": y0, "y1": y1}
            break
    # welcome band bbox: first tall text band in content region
    welcome = None
    wflags = [rowc[y] > 0 for y in body]  # placeholder
    # content-region rows with ink
    cc = []
    for y in body:
        c = sum(1 for x in range(cx0, cx1) if lum(px[x, y]) > thr)
        cc.append((y, c))
    ink_rows = [y for (y, c) in cc if c > 0]
    return {"size": [W, H], "ink_bbox": [minx, miny, maxx, maxy], "rules": hr, "selected": sel}


def main():
    render_path = (
        pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path("/tmp/render.png")
    )
    ref = Image.open(REF).convert("RGB")
    ren = Image.open(render_path).convert("RGB")
    if ren.size != ref.size:
        ren = ren.resize(ref.size)
    W, H = ref.size

    diff = ImageChops.difference(ref, ren)
    # metrics
    import math

    dp = diff.load()
    rp = ref.load()
    np_ = ren.load()
    total = W * H
    s_abs = 0
    s_sq = 0
    changed = 0
    ref_ink = 0
    ren_ink = 0
    for y in range(H):
        for x in range(W):
            a = rp[x, y]
            b = np_[x, y]
            d = abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])
            s_abs += d
            s_sq += (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2
            if d > 60:
                changed += 1
            if lum(a) > 70:
                ref_ink += 1
            if lum(b) > 70:
                ren_ink += 1
    mae = s_abs / (total * 3)
    rmse = math.sqrt(s_sq / (total * 3))
    pct_changed = 100.0 * changed / total

    # amplified diff
    amp = diff.point(lambda v: min(255, v * 4))
    amp.save(EV / "diff_amplified.png")

    # side by side
    sbs = Image.new("RGB", (W * 2 + 20, H), (20, 20, 20))
    sbs.paste(ref, (0, 0))
    sbs.paste(ren, (W + 20, 0))
    sbs.save(EV / "side_by_side.png")

    # 50% overlay
    overlay = Image.blend(ref, ren, 0.5)
    overlay.save(EV / "overlay_50.png")
    ren.save(EV / "render.png")
    ref.save(EV / "reference.png")

    g_ref = geometry(ref)
    g_ren = geometry(ren)

    report = {
        "mae": round(mae, 3),
        "rmse": round(rmse, 3),
        "pct_pixels_changed_gt60": round(pct_changed, 3),
        "ref_ink_px": ref_ink,
        "render_ink_px": ren_ink,
        "ref": g_ref,
        "render": g_ren,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
