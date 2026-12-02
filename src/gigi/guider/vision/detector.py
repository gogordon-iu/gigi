"""
Object detectors for Guider-We.

Backends, picked from the model file extension:

* ``.pt``   -> Ultralytics YOLO (YOLO11 / YOLOv8 / YOLOE). Needs ``ultralytics``
  and torch. Best for development and training.
* ``.onnx`` -> OpenCV DNN. No torch needed; runs on the Pi / Orange Pi CPU.
* ``.rknn`` -> Rockchip NPU via ``rknnlite`` (Orange Pi 5 Pro, ~6 TOPS).
* no model  -> ``NullDetector`` (depth-only guidance still works).

All backends return :class:`gigi.guider.types.Detection` with labels already
normalised to the Guider taxonomy.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from gigi.guider.config import PROJECT_ROOT, VisionConfig
from gigi.guider.types import Detection
from gigi.guider.vision.taxonomy import COCO80, GUIDER_CLASSES, normalize_label

logger = logging.getLogger(__name__)

MODELS_DIR = PROJECT_ROOT / "models" / "guider"


class Detector:
    name = "base"
    class_names: list[str] = []

    def detect(self, image: np.ndarray) -> list[Detection]:
        raise NotImplementedError


class NullDetector(Detector):
    name = "none"

    def detect(self, image: np.ndarray) -> list[Detection]:
        return []


# ---------------------------------------------------------------------------
class UltralyticsDetector(Detector):
    name = "ultralytics"

    def __init__(self, path: str, cfg: VisionConfig):
        from ultralytics import YOLO

        self.cfg = cfg
        self.model = YOLO(path)
        names = self.model.names
        self.class_names = [names[i] for i in sorted(names)] if isinstance(names, dict) else list(names)

    def detect(self, image: np.ndarray) -> list[Detection]:
        res = self.model.predict(image, conf=self.cfg.min_confidence, iou=self.cfg.iou_threshold,
                                 imgsz=self.cfg.input_size, verbose=False)[0]
        out = []
        for box, conf, cls in zip(res.boxes.xyxy.cpu().numpy(), res.boxes.conf.cpu().numpy(),
                                  res.boxes.cls.cpu().numpy().astype(int)):
            out.append(Detection(normalize_label(self.class_names[cls]), float(conf),
                                 tuple(int(v) for v in box)))
        return out


# ---------------------------------------------------------------------------
def _yolo_postprocess(pred: np.ndarray, scale: float, pad: tuple[int, int], names: list[str],
                      cfg: VisionConfig, shape: tuple[int, int]) -> list[Detection]:
    """Decode a YOLOv8/YOLO11 head output of shape (1, 4+nc, N) or (1, N, 4+nc)."""
    p = np.squeeze(pred)
    if p.ndim != 2:
        return []
    nc4 = 4 + len(names)
    if p.shape[0] == nc4 and p.shape[1] != nc4:
        p = p.T  # (4+nc, N) -> (N, 4+nc)
    elif p.shape[1] != nc4 and p.shape[0] < p.shape[1]:
        p = p.T  # unknown class count: channels are the short axis
    boxes, scores = p[:, :4], p[:, 4:]
    cls = scores.argmax(1)
    conf = scores[np.arange(len(cls)), cls]
    keep = conf >= cfg.min_confidence
    boxes, conf, cls = boxes[keep], conf[keep], cls[keep]
    if len(conf) == 0:
        return []
    cx, cy, w, h = boxes.T
    x1 = (cx - w / 2 - pad[0]) / scale
    y1 = (cy - h / 2 - pad[1]) / scale
    rects = np.stack([x1, y1, w / scale, h / scale], 1)
    idx = cv2.dnn.NMSBoxes(rects.tolist(), conf.tolist(), cfg.min_confidence, cfg.iou_threshold)
    out = []
    H, W = shape
    for i in np.array(idx).flatten():
        x, y, bw, bh = rects[i]
        box = (int(max(x, 0)), int(max(y, 0)), int(min(x + bw, W - 1)), int(min(y + bh, H - 1)))
        label = names[cls[i]] if cls[i] < len(names) else str(cls[i])
        out.append(Detection(normalize_label(label), float(conf[i]), box))
    return out


def _fix_names(names: list[str], pred: np.ndarray) -> list[str]:
    """If the sidecar names don't match the model's class count, guess from the count."""
    shape = np.squeeze(pred).shape
    if len(shape) != 2 or (len(names) + 4) in shape:
        return names
    nc = min(shape) - 4
    if nc == len(GUIDER_CLASSES):
        return list(GUIDER_CLASSES)
    if nc == len(COCO80):
        return list(COCO80)
    logger.warning("Model has %d classes but no names file; add <model>.names.json", nc)
    return [f"class{i}" for i in range(nc)]


def _letterbox(img: np.ndarray, size: int) -> tuple[np.ndarray, float, tuple[int, int]]:
    h, w = img.shape[:2]
    s = size / max(h, w)
    nw, nh = int(round(w * s)), int(round(h * s))
    canvas = np.full((size, size, 3), 114, np.uint8)
    px, py = (size - nw) // 2, (size - nh) // 2
    canvas[py:py + nh, px:px + nw] = cv2.resize(img, (nw, nh))
    return canvas, s, (px, py)


def _load_names(model_path: Path, n_classes: Optional[int] = None) -> list[str]:
    """Class names from a sidecar ``<model>.names.json`` / data.yaml, else guess."""
    for cand in (model_path.with_suffix(".names.json"), model_path.parent / "names.json"):
        if cand.exists():
            data = json.loads(cand.read_text())
            return [data[str(i)] for i in range(len(data))] if isinstance(data, dict) else list(data)
    try:  # Ultralytics embeds names in ONNX metadata
        import onnx  # type: ignore

        meta = {p.key: p.value for p in onnx.load(str(model_path)).metadata_props}
        if "names" in meta:
            import ast

            d = ast.literal_eval(meta["names"])
            return [d[i] for i in sorted(d)]
    except Exception:
        pass
    if n_classes == len(GUIDER_CLASSES):
        return list(GUIDER_CLASSES)
    return list(COCO80)


class OnnxDetector(Detector):
    name = "onnx"

    def __init__(self, path: str, cfg: VisionConfig):
        self.cfg = cfg
        self.net = cv2.dnn.readNetFromONNX(path)
        self.class_names = _load_names(Path(path))

    def detect(self, image: np.ndarray) -> list[Detection]:
        img, s, pad = _letterbox(image, self.cfg.input_size)
        blob = cv2.dnn.blobFromImage(img, 1 / 255.0, swapRB=True)
        self.net.setInput(blob)
        pred = self.net.forward()
        self.class_names = _fix_names(self.class_names, pred)
        return _yolo_postprocess(pred, s, pad, self.class_names, self.cfg, image.shape[:2])


class RknnDetector(Detector):
    """RK3588 NPU (Orange Pi 5 Pro). Expects an Ultralytics ``format=rknn`` export."""

    name = "rknn"

    def __init__(self, path: str, cfg: VisionConfig):
        from rknnlite.api import RKNNLite  # type: ignore

        self.cfg = cfg
        self.rknn = RKNNLite()
        if self.rknn.load_rknn(path) != 0 or self.rknn.init_runtime(
                core_mask=RKNNLite.NPU_CORE_0_1_2) != 0:
            raise RuntimeError(f"Could not load RKNN model {path}")
        self.class_names = _load_names(Path(path))

    def detect(self, image: np.ndarray) -> list[Detection]:
        img, s, pad = _letterbox(image, self.cfg.input_size)
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        outputs = self.rknn.inference(inputs=[np.expand_dims(rgb, 0)])
        self.class_names = _fix_names(self.class_names, outputs[0])
        return _yolo_postprocess(outputs[0], s, pad, self.class_names, self.cfg, image.shape[:2])


# ---------------------------------------------------------------------------
def find_default_model() -> Optional[Path]:
    """Prefer the fine-tuned Guider model, then a stock YOLO11/YOLOv8 export."""
    for stem in ("best", "guider", "yolo11s", "yolo11n", "yolov8n"):
        for ext in (".rknn", ".onnx", ".pt"):
            p = MODELS_DIR / f"{stem}{ext}"
            if p.exists():
                return p
    return None


def create_detector(cfg: VisionConfig) -> Detector:
    path = Path(cfg.model_path) if cfg.model_path else find_default_model()
    if path is None:
        logger.warning("No vision model found in %s - running depth-only. "
                       "Run tools/guider/get_model.py to download YOLO11.", MODELS_DIR)
        return NullDetector()
    if not path.is_absolute() and not path.exists():
        path = PROJECT_ROOT / path
    ext = path.suffix.lower()
    try:
        if ext == ".rknn":
            det: Detector = RknnDetector(str(path), cfg)
        elif ext == ".onnx":
            det = OnnxDetector(str(path), cfg)
        else:
            det = UltralyticsDetector(str(path), cfg)
        logger.info("Vision model %s loaded with %s backend (%d classes)",
                    path.name, det.name, len(det.class_names))
        return det
    except Exception as exc:
        logger.error("Could not load vision model %s: %s - running depth-only", path, exc)
        return NullDetector()
