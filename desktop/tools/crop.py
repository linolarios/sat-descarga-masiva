#!/usr/bin/env python3
"""Crop reference regions for visual inspection (evidence only)."""

from __future__ import annotations

import pathlib

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
REF = ROOT / "design" / "reference-1536x1024.png"
OUT = pathlib.Path("/tmp/crops")
OUT.mkdir(exist_ok=True)

im = Image.open(REF).convert("RGB")

CROPS = {
    "header": (16, 19, 1519, 108),
    "welcome": (440, 180, 1200, 360),
    "menu": (440, 430, 1480, 760),
    "status_client": (16, 160, 1000, 360),
    "footer": (16, 900, 1000, 1000),
    "artwork": (30, 200, 420, 720),
    "full": (0, 0, 1536, 1024),
}

for name, box in CROPS.items():
    c = im.crop(box)
    # upscale small crops 2x nearest for legibility of glyph style
    if name not in ("full",):
        c = c.resize((c.width * 2, c.height * 2), Image.NEAREST)
    path = OUT / f"{name}.png"
    c.save(path)
    print(name, box, "->", path, c.size)
