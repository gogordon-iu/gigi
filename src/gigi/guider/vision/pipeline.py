"""Perception pipeline: frame -> detections, corridor, hazards, landmarks."""

from __future__ import annotations

import logging
import time
from typing import Optional

import cv2
import numpy as np

from gigi.guider.config import GuiderConfig
from gigi.guider.types import Detection, Frame, Landmark, PathSectors, Perception
from gigi.guider.vision.detector import Detector, create_detector
from gigi.guider.vision.geometry import CameraGeometry
from gigi.guider.vision.hazards import OBSTACLE_CATEGORIES, build_hazards, traffic_light_state
from gigi.guider.vision.landmarks import MarkerFinder, TextReader
from gigi.guider.vision.taxonomy import ELEVATED, TYPICAL_HEIGHT_M, category_of

logger = logging.getLogger(__name__)


class PerceptionPipeline:
    def __init__(self, cfg: GuiderConfig, detector: Optional[Detector] = None):
        self.cfg = cfg
        self.detector = detector if detector is not None else create_detector(cfg.vision)
        self.markers = MarkerFinder(cfg.vision.aruco_dict, cfg.vision.aruco_marker_size_m)
        self._ocr: Optional[TextReader] = None
        self._geom: Optional[CameraGeometry] = None
        self._frame_i = 0
        self._last_dets: list[Detection] = []

    # ------------------------------------------------------------------
    def geometry(self, frame: Frame) -> CameraGeometry:
        g = self._geom
        if g is None or (g.w, g.h) != (frame.width, frame.height):
            g = self._geom = CameraGeometry(self.cfg.camera, frame.width, frame.height)
        return g

    @property
    def ocr(self) -> TextReader:
        if self._ocr is None:
            self._ocr = TextReader()
        return self._ocr

    def process(self, frame: Frame) -> Perception:
        t0 = time.time()
        geom = self.geometry(frame)
        if self._frame_i % max(self.cfg.vision.detect_every_n, 1) == 0:
            try:
                dets = self.detector.detect(frame.color)
            except Exception as exc:
                logger.warning("Detector failed: %s", exc)
                dets = []
            self._last_dets = [d for d in dets if d.confidence >= self.cfg.vision.min_confidence]
        self._frame_i += 1
        dets = self._last_dets
        for d in dets:
            self._locate(d, frame, geom)
            if d.label == "traffic_light":
                state = traffic_light_state(frame.color, d.box)
                if state:
                    d.attributes["light"] = state

        dropoff = None
        if frame.depth is not None:
            sectors, dropoff = geom.analyze_depth(frame.depth, self.cfg.safety)
        else:
            obstacle_labels = {d.label for d in dets if category_of(d.label) in OBSTACLE_CATEGORIES}
            sectors = geom.sectors_from_detections(dets, self.cfg.safety, obstacle_labels)

        hazards = build_hazards(dets, sectors, dropoff, self.cfg.safety, self.cfg.vision)
        landmarks: list[Landmark] = self.markers.find(frame.color, geom, frame.depth)
        for d in dets:
            landmarks.append(Landmark("object", d.label, d.distance_m, d.bearing_deg, d.confidence))
        return Perception(frame=frame, detections=dets, hazards=hazards, sectors=sectors,
                          landmarks=landmarks, latency_ms=(time.time() - t0) * 1000)

    def read_text(self, frame: Frame) -> list[Landmark]:
        return self.ocr.read(frame.color, self.geometry(frame))

    # ------------------------------------------------------------------
    def _locate(self, d: Detection, frame: Frame, geom: CameraGeometry) -> None:
        x1, y1, x2, y2 = d.box
        d.bearing_deg = geom.bearing_deg((x1 + x2) / 2)
        if frame.depth is not None:
            dx, dy = (x2 - x1) // 4, (y2 - y1) // 4
            patch = frame.depth[y1 + dy:y2 - dy, x1 + dx:x2 - dx]
            vals = patch[(patch > 0.15) & (patch < 15)]
            if vals.size >= 5:
                d.distance_m = float(np.percentile(vals, 20))
                return
        dist = None
        if d.label not in ELEVATED and y2 < frame.height - 3:
            dist = geom.ground_distance(y2)
        if dist is None and d.label in TYPICAL_HEIGHT_M:
            dist = geom.size_distance(TYPICAL_HEIGHT_M[d.label], y2 - y1)
        d.distance_m = dist


# ---------------------------------------------------------------------------
_SEV_COLOURS = {0: (200, 200, 200), 1: (0, 215, 255), 2: (0, 140, 255), 3: (0, 0, 255), 4: (0, 0, 255)}  # BGR


def annotate(p: Perception, state: str = "", extra: str = "") -> np.ndarray:
    """Draw detections, corridor sectors and state on a copy of the frame."""
    img = p.frame.color.copy()
    h, w = img.shape[:2]
    for d in p.detections:
        x1, y1, x2, y2 = d.box
        cat = category_of(d.label)
        col = (0, 0, 255) if cat in ("vehicle", "traffic", "stairs", "dropoff", "crossing") else (
            0, 200, 0) if cat == "landmark" else (255, 160, 0)
        cv2.rectangle(img, (x1, y1), (x2, y2), col, 2)
        txt = f"{d.label} {d.confidence:.2f}"
        if d.distance_m is not None:
            txt += f" {d.distance_m:.1f}m"
        if "light" in d.attributes:
            txt += f" [{d.attributes['light']}]"
        cv2.putText(img, txt, (x1, max(y1 - 6, 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 2)
    for lm in p.landmarks:
        if lm.kind == "marker":
            cv2.putText(img, f"marker {lm.ident}", (10, h - 40), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 160, 0), 2)
    # corridor bar along the bottom
    s: PathSectors = p.sectors
    for i, name in enumerate(("left", "center", "right")):
        v = getattr(s, name)
        col = (0, 180, 0) if v > 2.5 else (0, 200, 255) if v > 1.2 else (0, 0, 255)
        x0 = int(i * w / 3)
        cv2.rectangle(img, (x0 + 2, h - 18), (int((i + 1) * w / 3) - 2, h - 2), col, -1)
        label = "clear" if v == float("inf") else f"{v:.1f}m"
        cv2.putText(img, label, (x0 + 8, h - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)
    if p.hazards:
        top = p.hazards[0]
        cv2.putText(img, top.message[:60], (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    _SEV_COLOURS.get(int(top.severity), (255, 255, 255)), 2)
    if state:
        cv2.putText(img, state + (" " + extra if extra else ""), (w - 260, 22),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 0), 2)
    return img
