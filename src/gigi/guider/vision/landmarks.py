"""
Destination cues: ArUco markers, objects and sign text (OCR).

For the user study the course is marked with printed ArUco markers (print
them with ``tools/guider/make_markers.py``): each destination or waypoint is
a marker id. Gigi steers towards the marker and gives the "arrived" pat when
it is within arrival distance. Destinations can also be an object class
("door", "elevator", "bench") or text on a sign ("201", "EXIT").
"""

from __future__ import annotations

import logging
from typing import Optional

import cv2
import numpy as np

from gigi.guider.types import Landmark
from gigi.guider.vision.geometry import CameraGeometry

logger = logging.getLogger(__name__)


class MarkerFinder:
    def __init__(self, dict_name: str, marker_size_m: float):
        self.size_m = marker_size_m
        self._detector = None
        try:
            d = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, dict_name))
            self._detector = cv2.aruco.ArucoDetector(d, cv2.aruco.DetectorParameters())
        except Exception as exc:
            logger.warning("ArUco not available (%s); marker destinations disabled", exc)

    def find(self, image: np.ndarray, geom: CameraGeometry,
             depth: Optional[np.ndarray] = None) -> list[Landmark]:
        if self._detector is None:
            return []
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        corners, ids, _ = self._detector.detectMarkers(gray)
        out = []
        if ids is None:
            return out
        for c, i in zip(corners, ids.flatten()):
            pts = c.reshape(4, 2)
            side = float(np.mean([np.linalg.norm(pts[k] - pts[(k + 1) % 4]) for k in range(4)]))
            cx, cy = pts.mean(0)
            dist = geom.size_distance(self.size_m, side)
            if depth is not None:
                x1, y1 = pts.min(0).astype(int)
                x2, y2 = pts.max(0).astype(int)
                patch = depth[max(y1, 0):y2, max(x1, 0):x2]
                vals = patch[(patch > 0.15) & (patch < 10)]
                if vals.size:
                    dist = float(np.median(vals))
            out.append(Landmark("marker", str(int(i)), dist, geom.bearing_deg(float(cx))))
        return out


class TextReader:
    """OCR for "read the sign". Uses pytesseract, else easyocr, else nothing."""

    def __init__(self):
        self.backend = None
        try:
            import pytesseract  # type: ignore

            pytesseract.get_tesseract_version()
            self._tess = pytesseract
            self.backend = "tesseract"
        except Exception:
            try:
                import easyocr  # type: ignore

                self._easy = easyocr.Reader(["en"], gpu=False, verbose=False)
                self.backend = "easyocr"
            except Exception:
                logger.info("No OCR engine (install tesseract-ocr + pytesseract); sign reading disabled")

    @property
    def available(self) -> bool:
        return self.backend is not None

    def read(self, image: np.ndarray, geom: Optional[CameraGeometry] = None) -> list[Landmark]:
        """Return text lines with bearing. Empty list if nothing readable."""
        if self.backend is None:
            return []
        out: list[Landmark] = []
        try:
            if self.backend == "tesseract":
                gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
                gray = cv2.resize(gray, None, fx=1.5, fy=1.5)
                data = self._tess.image_to_data(gray, output_type=self._tess.Output.DICT)
                for txt, conf, x, w in zip(data["text"], data["conf"], data["left"], data["width"]):
                    if txt.strip() and float(conf) > 55:
                        u = (x + w / 2) / 1.5
                        b = geom.bearing_deg(u) if geom else 0.0
                        out.append(Landmark("text", txt.strip(), None, b, float(conf) / 100))
            else:
                for box, txt, conf in self._easy.readtext(image):
                    if conf > 0.4:
                        u = float(np.mean([p[0] for p in box]))
                        b = geom.bearing_deg(u) if geom else 0.0
                        out.append(Landmark("text", txt.strip(), None, b, float(conf)))
        except Exception as exc:
            logger.warning("OCR failed: %s", exc)
        return out
