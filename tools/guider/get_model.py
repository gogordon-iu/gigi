#!/usr/bin/env python3
"""
Get a ready-to-run vision model for Guider-We (no training needed).

Option A (default) - stock YOLO11 trained on COCO. Already detects people,
vehicles, bicycles, traffic lights, STOP SIGNS, fire hydrants, benches,
chairs, tables, couches, plants and suitcases:

    python tools/guider/get_model.py                 # yolo11n -> models/guider/yolo11n.onnx
    python tools/guider/get_model.py --size s        # more accurate, slower

Option B - open-vocabulary YOLO-World with the full Guider class list baked
in. Detects doors, stairs, curbs, crosswalks, poles, elevators, exit signs...
out of the box (lower accuracy than a fine-tuned model, but zero training):

    python tools/guider/get_model.py --open-vocab    # -> models/guider/guider.onnx

Option C - train your own: see tools/guider/train_vision.py.

Run this on a machine with internet + pip install ultralytics; copy the
models/guider/ folder to the robot. The robot only needs OpenCV to run the
.onnx file (or rknn-toolkit-lite2 for .rknn).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
OUT = ROOT / "models" / "guider"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--size", default="n", choices=["n", "s", "m"], help="model size")
    ap.add_argument("--open-vocab", action="store_true", help="YOLO-World with Guider classes")
    ap.add_argument("--imgsz", type=int, default=640)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    if a.open_vocab:
        from ultralytics import YOLOWorld

        from gigi.guider.vision.taxonomy import GUIDER_CLASSES

        model = YOLOWorld(f"yolov8{a.size}-worldv2.pt")
        model.set_classes([c.replace("_", " ") for c in GUIDER_CLASSES])
        stem = "guider"
        pt = OUT / f"{stem}.pt"
        model.save(str(pt))
        names = list(GUIDER_CLASSES)
    else:
        from ultralytics import YOLO

        model = YOLO(f"yolo11{a.size}.pt")
        stem = f"yolo11{a.size}"
        pt = OUT / f"{stem}.pt"
        src = Path(model.ckpt_path) if getattr(model, "ckpt_path", None) else Path(f"yolo11{a.size}.pt")
        if src.exists() and src.resolve() != pt.resolve():
            shutil.copy2(src, pt)
        names = [model.names[i] for i in sorted(model.names)]

    onnx = Path(model.export(format="onnx", imgsz=a.imgsz, opset=12, simplify=True))
    dest = OUT / f"{stem}.onnx"
    if onnx.resolve() != dest.resolve():
        shutil.move(str(onnx), dest)
    dest.with_suffix(".names.json").write_text(json.dumps(names, indent=1))
    print(f"Ready: {dest} ({len(names)} classes). Start the robot with: gigi guide --model {dest.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
