#!/usr/bin/env python3
"""page_metrics.py — printability numbers for a finished coloring page image (PNG/JPG): numpy + OpenCV.

    python3 tools/page_metrics.py page1.png page2.png      # JSON, one entry per page

  ink_pct        share of the page that is dark ink (< 128)
  gray_pct       share that is neither clean white (> 215) nor clean ink (< 40): shading / anti-alias / gray fills
  regions        white areas >= 0.05 % of the page, i.e. things a child can color
  tiny_regions   white areas between 0.002 % and 0.05 %: fiddly slivers
  speckles       ink blobs < 0.01 % of the page: dust, fur texture, noise
Images are scaled to 1200 px on the long side first so pages of different sizes compare.
"""
import json
import sys

import cv2
import numpy as np


def metrics(path: str) -> dict:
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise SystemExit(f"cannot read {path}")
    if img.ndim == 3 and img.shape[2] == 4:              # transparent -> white
        a = img[:, :, 3:4] / 255.0
        img = (img[:, :, :3] * a + 255 * (1 - a)).astype(np.uint8)
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    s = 1200 / max(g.shape)
    g = cv2.resize(g, (round(g.shape[1] * s), round(g.shape[0] * s)), interpolation=cv2.INTER_AREA)
    total = g.size
    ink = g < 128
    out = {"ink_pct": round(100 * ink.mean(), 2), "gray_pct": round(100 * ((g >= 40) & (g <= 215)).mean(), 2)}
    n, _, st, _ = cv2.connectedComponentsWithStats((~ink).astype(np.uint8), connectivity=4)
    areas = st[1:, cv2.CC_STAT_AREA] / total
    out["regions"] = int((areas >= 0.0005).sum())
    out["tiny_regions"] = int(((areas >= 0.00002) & (areas < 0.0005)).sum())
    n, _, st, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    out["speckles"] = int((st[1:, cv2.CC_STAT_AREA] / total < 0.0001).sum())
    return out


if __name__ == "__main__":
    print(json.dumps({p: metrics(p) for p in sys.argv[1:]}, indent=1))
