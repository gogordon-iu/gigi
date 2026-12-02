#!/usr/bin/env python3
"""
Fine-tune the Guider-We detector (YOLO11) on the indoor + outdoor dataset.

Why YOLO11: it is the most accurate real-time detector that still runs on the
robot - ~15-25 FPS for yolo11n/s on the Orange Pi 5 Pro NPU (RKNN) or the
OAK-D's own VPU, and it starts from COCO weights that already know people,
vehicles, traffic lights and stop signs. Fine-tuning adds the BVI-specific
classes (doors, stairs, curbs, crosswalks, poles, ...).

Run on a laptop / lab PC with a GPU (Colab works too); copy the result to the
robot. Steps:

    python tools/guider/prepare_dataset.py --coco 6000 --openimages 6000 --yolo <roboflow>/data.yaml
    python tools/guider/train_vision.py --model yolo11s.pt --epochs 120
    # -> models/guider/best.pt, best.onnx, best.names.json
    python tools/guider/export_rknn.py models/guider/best.onnx   # optional, Orange Pi NPU

Augmentations are tuned for a body-worn / wheeled camera: strong brightness
and colour jitter (indoor lights, sun, night), small rotations (bag sway),
motion-like scale changes, and left/right flips (safe because the labels have
no left/right meaning).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT / "datasets" / "guider" / "data.yaml"))
    ap.add_argument("--model", default="yolo11s.pt", help="yolo11n.pt (fastest) / yolo11s.pt / yolo11m.pt")
    ap.add_argument("--epochs", type=int, default=120)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=-1, help="-1 = auto")
    ap.add_argument("--device", default=None, help="0 for GPU 0, cpu, mps")
    ap.add_argument("--name", default="guider")
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()

    from ultralytics import YOLO

    model = YOLO(a.model)
    model.train(
        data=a.data, epochs=a.epochs, imgsz=a.imgsz, batch=a.batch, device=a.device,
        project=str(ROOT / "runs" / "guider"), name=a.name, exist_ok=True, resume=a.resume,
        patience=30, cos_lr=True, close_mosaic=15,
        hsv_h=0.02, hsv_s=0.7, hsv_v=0.5,  # lighting: indoor, sun, dusk
        degrees=5.0, translate=0.1, scale=0.6, shear=2.0, perspective=0.0005,
        fliplr=0.5, mosaic=1.0, mixup=0.1, copy_paste=0.0,
    )
    best = ROOT / "runs" / "guider" / a.name / "weights" / "best.pt"
    out = ROOT / "models" / "guider"
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(best, out / "best.pt")

    trained = YOLO(str(out / "best.pt"))
    metrics = trained.val(data=a.data, imgsz=a.imgsz, device=a.device)
    print(f"\nmAP50-95: {metrics.box.map:.3f}   mAP50: {metrics.box.map50:.3f}")
    names = trained.names
    # Per-class mAP50-95 - check the safety classes (stop_sign, stairs, curb, crosswalk) closely.
    per_class = {names[i]: round(float(metrics.box.maps[i]), 3) for i in range(len(names))}
    for n, m in sorted(per_class.items(), key=lambda x: x[1]):
        print(f"  {n:16s} {m:.3f}")
    onnx_path = Path(trained.export(format="onnx", imgsz=a.imgsz, opset=12, simplify=True, dynamic=False))
    shutil.move(str(onnx_path), out / "best.onnx")
    (out / "best.names.json").write_text(json.dumps([names[i] for i in sorted(names)], indent=1))
    (out / "metrics.json").write_text(json.dumps({"map50_95": float(metrics.box.map),
                                                  "map50": float(metrics.box.map50),
                                                  "per_class_map50_95": per_class}, indent=1))
    print(f"Saved {out / 'best.pt'}, {out / 'best.onnx'} and class names. "
          "The robot picks models/guider/best.* automatically.")


if __name__ == "__main__":
    main()
