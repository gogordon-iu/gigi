"""
Turn detections + corridor depth into prioritised hazards.

Rules follow the Guider-We plan:

* Obstacles in the walking corridor -> caution (steer), stop, or emergency.
* Curbs / drop-offs, stairs, crosswalks, stop signs and traffic lights are
  "decision" hazards: Gigi stops, says what it sees and waits for the user to
  say or press "go". It never tells the user to cross.
* Safety-relevant detections with low confidence are flagged ``uncertain`` so
  the robot stops and says it is unsure (users catch only ~half of recognition
  errors, so guessing is worse than asking).
"""

from __future__ import annotations

from typing import Optional

import cv2
import numpy as np

from gigi.guider.config import SafetyConfig, VisionConfig
from gigi.guider.types import Detection, Hazard, HazardKind, PathSectors, Severity
from gigi.guider.vision.taxonomy import category_of

SAFETY_RELEVANT = {"stairs", "escalator", "curb", "pothole", "crosswalk", "stop_sign",
                   "traffic_light", "car", "bus", "truck", "motorcycle", "bicycle", "scooter"}

OBSTACLE_CATEGORIES = {"obstacle", "person", "vehicle"}


def traffic_light_state(image: np.ndarray, box) -> Optional[str]:
    """Rough red / yellow / green estimate from the lit pixels in the box."""
    x1, y1, x2, y2 = box
    crop = image[max(y1, 0):y2, max(x1, 0):x2]
    if crop.size == 0:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    lit = (s > 90) & (v > 150)
    red = np.count_nonzero(lit & ((h < 10) | (h > 165)))
    yellow = np.count_nonzero(lit & (h >= 15) & (h <= 35))
    green = np.count_nonzero(lit & (h >= 45) & (h <= 95))
    counts = {"red": red, "yellow": yellow, "green": green}
    best = max(counts, key=counts.get)
    return best if counts[best] >= max(6, 0.02 * crop.shape[0] * crop.shape[1]) else None


def _side(bearing: float) -> str:
    return "on your left" if bearing < -15 else "on your right" if bearing > 15 else "ahead"


def _dist_words(d: Optional[float]) -> str:
    if d is None:
        return ""
    if d < 1.0:
        return " very close"
    return f", {d:.0f} metres"


def build_hazards(detections: list[Detection], sectors: PathSectors, dropoff_m: Optional[float],
                  safety: SafetyConfig, vision: VisionConfig) -> list[Hazard]:
    hz: list[Hazard] = []

    # --- corridor obstacles (from depth or monocular boxes) -----------------
    c = sectors.center
    if c < float("inf"):
        blocker = _nearest_in_center(detections)
        name = blocker.label.replace("_", " ") if blocker else "obstacle"
        if c < safety.emergency_distance_m:
            hz.append(Hazard(HazardKind.OBSTACLE, Severity.EMERGENCY, f"Stop! {name.capitalize()} right in front.", c))
        elif c < safety.stop_distance_m:
            hz.append(Hazard(HazardKind.OBSTACLE, Severity.STOP, f"{name.capitalize()} ahead. Stopping.", c))
        elif c < safety.caution_distance_m:
            turn = "left" if sectors.left > sectors.right else "right"
            hz.append(Hazard(HazardKind.OBSTACLE, Severity.CAUTION,
                             f"{name.capitalize()} ahead, going {turn}.", c,
                             bearing_deg=-20 if turn == "left" else 20))

    if dropoff_m is not None and dropoff_m < 2.5:
        hz.append(Hazard(HazardKind.DROPOFF, Severity.DECISION,
                         f"Drop-off ahead{_dist_words(dropoff_m)}. Waiting for you.", dropoff_m))

    # --- labelled hazards ---------------------------------------------------
    for d in detections:
        uncertain = d.label in SAFETY_RELEVANT and d.confidence < vision.confident_threshold
        dist = d.distance_m
        near = lambda r: dist is None or dist <= r  # noqa: E731
        cat = category_of(d.label)
        side = _side(d.bearing_deg)
        h: Optional[Hazard] = None
        if d.label in ("stairs", "escalator") and near(4.0):
            h = Hazard(HazardKind.STAIRS, Severity.DECISION,
                       f"{'Stairs' if d.label == 'stairs' else 'Escalator'} {side}{_dist_words(dist)}. Waiting for you.", dist)
        elif d.label in ("curb", "pothole") and near(2.5) and abs(d.bearing_deg) < 30:
            h = Hazard(HazardKind.DROPOFF, Severity.DECISION,
                       f"{'Curb' if d.label == 'curb' else 'Hole in the ground'} {side}{_dist_words(dist)}. Waiting for you.", dist)
        elif d.label == "crosswalk" and near(5.0):
            h = Hazard(HazardKind.CROSSING, Severity.DECISION,
                       "Crossing detected. I'll wait. You decide when to go.", dist)
        elif d.label == "stop_sign" and near(8.0):
            sev = Severity.DECISION if near(4.0) else Severity.CAUTION
            h = Hazard(HazardKind.STOP_SIGN, sev, f"Stop sign {side}{_dist_words(dist)}. Street crossing likely.", dist)
        elif d.label == "traffic_light" and near(15.0):
            state = d.attributes.get("light")
            colour = f" It looks {state}." if state else ""
            sev = Severity.DECISION if near(8.0) else Severity.INFO
            h = Hazard(HazardKind.TRAFFIC_LIGHT, sev, f"Traffic light {side}.{colour}", dist)
        elif cat == "vehicle" and near(6.0):
            in_path = abs(d.bearing_deg) < 15
            if dist is not None and dist < 2.0 and in_path:
                sev = Severity.EMERGENCY
            elif in_path:
                sev = Severity.STOP
            else:
                sev = Severity.CAUTION
            h = Hazard(HazardKind.VEHICLE, sev, f"{d.label.capitalize()} {side}{_dist_words(dist)}.", dist)
        elif d.label == "door" and near(3.0):
            h = Hazard(HazardKind.DOOR, Severity.INFO, f"Door {side}.", dist)
        elif d.label == "person" and near(3.0) and abs(d.bearing_deg) >= 15:
            h = Hazard(HazardKind.PERSON, Severity.INFO, f"Person {side}.", dist)
        if h is None:
            continue
        h.bearing_deg, h.confidence, h.uncertain = d.bearing_deg, d.confidence, uncertain
        if uncertain and h.severity >= Severity.CAUTION:
            h.severity = Severity.DECISION
            h.message = f"I'm not sure, maybe {d.label.replace('_', ' ')} {side}. You decide."
        hz.append(h)

    hz.sort(key=lambda x: (-int(x.severity), x.distance_m if x.distance_m is not None else 99))
    return hz


def _nearest_in_center(detections: list[Detection]) -> Optional[Detection]:
    cands = [d for d in detections if category_of(d.label) in OBSTACLE_CATEGORIES
             and abs(d.bearing_deg) < 15 and d.distance_m is not None]
    return min(cands, key=lambda d: d.distance_m) if cands else None
