#!/usr/bin/env python3
"""
Convert a Guider YOLO ONNX model to RKNN for the Orange Pi 5 Pro NPU (RK3588).

Run on an x86_64 Linux PC (rknn-toolkit2 does not run on the robot):

    pip install rknn-toolkit2
    python tools/guider/export_rknn.py models/guider/best.onnx --calib datasets/guider/images/val

Then copy ``models/guider/best.rknn`` and ``best.names.json`` to the robot and
install ``rknn-toolkit-lite2`` there. The robot prefers .rknn over .onnx.

INT8 quantisation (default when --calib is given) is ~3x faster; check that the
safety classes (stop_sign, stairs, curb, crosswalk) keep their accuracy, or
use --fp16 to skip quantisation.
"""

from __future__ import annotations

import argparse
import random
import shutil
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("onnx")
    ap.add_argument("--calib", default=None, help="folder of images for INT8 calibration")
    ap.add_argument("--n-calib", type=int, default=200)
    ap.add_argument("--fp16", action="store_true")
    ap.add_argument("--platform", default="rk3588")
    a = ap.parse_args()

    from rknn.api import RKNN  # type: ignore

    onnx = Path(a.onnx)
    out = onnx.with_suffix(".rknn")
    quant = bool(a.calib) and not a.fp16
    rk = RKNN(verbose=False)
    rk.config(mean_values=[[0, 0, 0]], std_values=[[255, 255, 255]], target_platform=a.platform)
    if rk.load_onnx(model=str(onnx)) != 0:
        raise SystemExit("load_onnx failed")
    ds_file = None
    if quant:
        imgs = [p for p in Path(a.calib).rglob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png"}]
        random.shuffle(imgs)
        ds_file = out.with_suffix(".calib.txt")
        ds_file.write_text("\n".join(str(p.resolve()) for p in imgs[: a.n_calib]))
    if rk.build(do_quantization=quant, dataset=str(ds_file) if ds_file else None) != 0:
        raise SystemExit("build failed")
    if rk.export_rknn(str(out)) != 0:
        raise SystemExit("export failed")
    names = onnx.with_suffix(".names.json")
    if names.exists() and names != out.with_suffix(".names.json"):
        shutil.copy2(names, out.with_suffix(".names.json"))
    print(f"Wrote {out} ({'INT8' if quant else 'FP16'})")


if __name__ == "__main__":
    main()
