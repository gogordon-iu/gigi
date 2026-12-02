"""Shared data types passed between Guider perception, decision and output."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

import numpy as np


@dataclass
class Frame:
    """One camera frame. ``depth`` is metres (float32, 0 = unknown) or None."""

    color: np.ndarray
    depth: Optional[np.ndarray] = None
    timestamp: float = field(default_factory=time.time)
    source: str = "unknown"

    @property
    def width(self) -> int:
        return int(self.color.shape[1])

    @property
    def height(self) -> int:
        return int(self.color.shape[0])


@dataclass
class Detection:
    label: str
    confidence: float
    box: tuple[int, int, int, int]  # x1, y1, x2, y2 in pixels
    distance_m: Optional[float] = None
    bearing_deg: float = 0.0  # negative = left of centre, positive = right
    attributes: dict = field(default_factory=dict)  # e.g. {"light": "red"}

    @property
    def center(self) -> tuple[float, float]:
        x1, y1, x2, y2 = self.box
        return (x1 + x2) / 2.0, (y1 + y2) / 2.0

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "confidence": round(self.confidence, 3),
            "box": list(self.box),
            "distance_m": None if self.distance_m is None else round(self.distance_m, 2),
            "bearing_deg": round(self.bearing_deg, 1),
            "attributes": self.attributes,
        }


class HazardKind(str, Enum):
    OBSTACLE = "obstacle"  # anything in the walking corridor
    DROPOFF = "dropoff"  # curb, step down, platform edge
    STAIRS = "stairs"
    CROSSING = "crossing"  # crosswalk / street crossing
    STOP_SIGN = "stop_sign"
    TRAFFIC_LIGHT = "traffic_light"
    VEHICLE = "vehicle"
    PERSON = "person"
    DOOR = "door"
    UNKNOWN = "unknown"


class Severity(int, Enum):
    INFO = 0  # worth mentioning in detailed mode
    CAUTION = 1  # steer around it / slow down
    DECISION = 2  # stop and let the user decide (crossings, stairs)
    STOP = 3  # stop now
    EMERGENCY = 4  # imminent collision / system failure


@dataclass
class Hazard:
    kind: HazardKind
    severity: Severity
    message: str  # one short sentence suitable for speech
    distance_m: Optional[float] = None
    bearing_deg: float = 0.0
    confidence: float = 1.0
    uncertain: bool = False  # confidence below the "confident" threshold

    @property
    def key(self) -> str:
        """Stable identifier used for debouncing across frames."""
        side = "L" if self.bearing_deg < -10 else "R" if self.bearing_deg > 10 else "C"
        return f"{self.kind.value}:{side}"

    def to_dict(self) -> dict:
        return {
            "kind": self.kind.value,
            "severity": self.severity.name,
            "message": self.message,
            "distance_m": None if self.distance_m is None else round(self.distance_m, 2),
            "bearing_deg": round(self.bearing_deg, 1),
            "confidence": round(self.confidence, 2),
            "uncertain": self.uncertain,
        }


@dataclass
class PathSectors:
    """Nearest obstacle distance (m) in the left / centre / right corridor."""

    left: float = float("inf")
    center: float = float("inf")
    right: float = float("inf")
    has_depth: bool = False

    def best_heading(self) -> str:
        options = {"left": self.left, "center": self.center, "right": self.right}
        # Prefer straight ahead when it is (nearly) as good as a turn.
        if self.center >= max(self.left, self.right) * 0.85:
            return "center"
        return max(options, key=options.get)

    def to_dict(self) -> dict:
        def f(v: float):
            return None if v == float("inf") else round(v, 2)

        return {"left": f(self.left), "center": f(self.center), "right": f(self.right),
                "has_depth": self.has_depth}


@dataclass
class Landmark:
    """A destination cue: ArUco marker, matched object, or OCR text."""

    kind: str  # marker | object | text
    ident: str  # marker id, class name or text
    distance_m: Optional[float]
    bearing_deg: float
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return {"kind": self.kind, "id": self.ident,
                "distance_m": None if self.distance_m is None else round(self.distance_m, 2),
                "bearing_deg": round(self.bearing_deg, 1), "confidence": round(self.confidence, 2)}


@dataclass
class Perception:
    """Everything the decision engine needs from one frame."""

    frame: Frame
    detections: list[Detection] = field(default_factory=list)
    hazards: list[Hazard] = field(default_factory=list)
    sectors: PathSectors = field(default_factory=PathSectors)
    landmarks: list[Landmark] = field(default_factory=list)
    latency_ms: float = 0.0

    def describe(self, max_items: int = 3) -> str:
        """One or two plain sentences describing what is ahead."""
        if not self.detections:
            return "" if self.hazards else "The path ahead looks clear."
        items = sorted(
            self.detections,
            key=lambda d: d.distance_m if d.distance_m is not None else 99.0,
        )[:max_items]
        parts = []
        for d in items:
            where = _direction_words(d.bearing_deg)
            dist = f" about {d.distance_m:.0f} metres" if d.distance_m and d.distance_m >= 1.5 else (
                " very close" if d.distance_m is not None else "")
            extra = f" ({d.attributes['light']})" if "light" in d.attributes else ""
            parts.append(f"a {d.label.replace('_', ' ')}{extra}{dist} {where}")
        return "I see " + ", ".join(parts) + "."


def _direction_words(bearing_deg: float) -> str:
    if bearing_deg < -25:
        return "to your left"
    if bearing_deg < -8:
        return "slightly left"
    if bearing_deg > 25:
        return "to your right"
    if bearing_deg > 8:
        return "slightly right"
    return "ahead"
