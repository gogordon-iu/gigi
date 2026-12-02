#!/usr/bin/env python3
"""
Bench test for Guider-We hardware: tappers, alert motor, wheels, buttons, camera.

Uses the pins in config/guider.json, so run it after wiring and before the
full app. Keep the robot on a stand (wheels off the ground) for the drive test.

    python tools/guider/test_hardware.py taps        # every tap pattern + alert motor
    python tools/guider/test_hardware.py pins        # each actuator alone, 0.3 s
    python tools/guider/test_hardware.py drive       # slow forward/turn/back, then brake
    python tools/guider/test_hardware.py buttons     # prints button presses for 20 s
    python tools/guider/test_hardware.py camera      # one frame + depth stats -> data/camera_test.jpg
    python tools/guider/test_hardware.py all
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from gigi.guider.config import GuiderConfig  # noqa: E402


def test_pins(cfg: GuiderConfig) -> None:
    from gigi.guider.gpio import OutputPin

    h = cfg.haptics
    for name, pin in (("left tapper", h.left_tapper), ("right tapper", h.right_tapper),
                      ("top tapper", h.top_tapper), ("alert motor", h.alert_motor)):
        if pin is None or pin < 0:
            print(f"{name}: not configured")
            continue
        p = OutputPin(h.driver, pin, h.gpio_chip, h.active_high, name)
        print(f"{name} (pin {pin}, {p.driver}) ON")
        p.set(True)
        time.sleep(0.3 if "motor" in name else 0.06)
        p.set(False)
        p.close()
        time.sleep(0.8)


def test_taps(cfg: GuiderConfig) -> None:
    from gigi.guider.haptics import DESCRIPTIONS, TRAINING_ORDER, HapticController

    hc = HapticController(cfg.haptics)
    print(f"Haptic driver: {cfg.haptics.driver}")
    for cue in TRAINING_ORDER:
        print(f"  {cue.value:10s} {DESCRIPTIONS[cue]}")
        hc.play(cue)
        time.sleep(2.5)
    hc.close()


def test_drive(cfg: GuiderConfig) -> None:
    from gigi.guider.drive import create_drive

    d = create_drive(cfg.drive, "wheel")
    print(f"Drive driver: {d.name}. Wheels should be OFF the ground.")
    for label, lin, ang in (("forward", 0.4, 0), ("turn left", 0, -0.5), ("turn right", 0, 0.5),
                            ("backward", -0.3, 0)):
        print(f"  {label}")
        t0 = time.time()
        while time.time() - t0 < 1.5:
            d.drive(lin, ang)
            time.sleep(0.1)
        d.brake()
        time.sleep(0.7)
    d.close()


def test_buttons(cfg: GuiderConfig) -> None:
    from gigi.guider.gpio import InputPin

    ic = cfg.inputs
    pins = {n: InputPin(ic.driver, getattr(ic, n), ic.gpio_chip, ic.active_low, n)
            for n in ("stop_button", "go_button", "ask_button", "emergency_button", "dock_sense")}
    prev = {n: False for n in pins}
    print("Press the buttons (20 s)...")
    t0 = time.time()
    while time.time() - t0 < 20:
        for n, p in pins.items():
            v = p.pressed()
            if v != prev[n]:
                print(f"  {n}: {'PRESSED' if v else 'released'}")
                prev[n] = v
        time.sleep(0.02)


def test_camera(cfg: GuiderConfig) -> None:
    import cv2
    import numpy as np

    from gigi.guider.camera import create_camera
    from gigi.guider.vision.pipeline import PerceptionPipeline, annotate

    cam = create_camera(cfg.camera)
    frame = None
    for _ in range(30):
        frame = cam.read()
        if frame is not None:
            break
    cam.stop()
    if frame is None:
        raise SystemExit("No frame from camera")
    print(f"Camera {cam.name}: {frame.width}x{frame.height}, depth={'yes' if frame.depth is not None else 'no'}")
    if frame.depth is not None:
        v = frame.depth[frame.depth > 0]
        print(f"  depth valid {100 * v.size / frame.depth.size:.0f}%  min {v.min():.2f} m  median {np.median(v):.2f} m")
    p = PerceptionPipeline(cfg).process(frame)
    print(f"  detections: {[(d.label, round(d.confidence, 2), d.distance_m and round(d.distance_m, 1)) for d in p.detections]}")
    print(f"  corridor: {p.sectors.to_dict()}  hazards: {[h.message for h in p.hazards]}")
    out = ROOT / "data" / "camera_test.jpg"
    out.parent.mkdir(exist_ok=True)
    cv2.imwrite(str(out), annotate(p))
    print(f"  saved {out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["taps", "pins", "drive", "buttons", "camera", "all"])
    ap.add_argument("--config", default=None)
    a = ap.parse_args()
    cfg = GuiderConfig.load(a.config)
    tests = {"pins": test_pins, "taps": test_taps, "drive": test_drive, "buttons": test_buttons,
             "camera": test_camera}
    for name, fn in tests.items():
        if a.what in (name, "all"):
            print(f"\n=== {name} ===")
            fn(cfg)


if __name__ == "__main__":
    main()
