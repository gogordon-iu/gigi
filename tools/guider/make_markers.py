#!/usr/bin/env python3
"""
Print ArUco destination markers for the study course.

    python tools/guider/make_markers.py --ids 1 2 3 --size-cm 15

Writes one PNG per marker to ``data/markers/`` sized for printing at 300 dpi.
Print at 100% scale, measure the black square, and set
``vision.aruco_marker_size_m`` in config/guider.json to that size (0.15 for
15 cm). Tape each marker at chest height at a destination or waypoint and
name it in ``destinations`` (e.g. ``"classroom": {"marker": 2}``).
"""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", type=int, nargs="+", default=[1, 2, 3, 4, 5])
    ap.add_argument("--size-cm", type=float, default=15.0)
    ap.add_argument("--dict", default="DICT_4X4_50")
    ap.add_argument("--out", default=str(ROOT / "data" / "markers"))
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    d = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, a.dict))
    px = int(a.size_cm / 2.54 * 300)
    margin = px // 4
    for i in a.ids:
        m = cv2.aruco.generateImageMarker(d, i, px)
        page = np.full((px + 2 * margin + 80, px + 2 * margin), 255, np.uint8)
        page[margin:margin + px, margin:margin + px] = m
        cv2.putText(page, f"Guider marker {i}  ({a.size_cm:g} cm)", (margin, px + margin + 55),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.4, 0, 3)
        path = out / f"marker_{i}.png"
        cv2.imwrite(str(path), page)
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
