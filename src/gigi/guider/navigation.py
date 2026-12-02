"""
Destinations and routes.

A destination is something the camera can recognise:

* ``marker``  - an ArUco marker id taped at the destination (most reliable;
  use these for the study course),
* ``object``  - a class from the vision model ("door", "elevator", "bench"),
* ``text``    - text on a sign, read with OCR ("201", "exit").

A route is an ordered list of destinations (waypoints). Gigi pats the user
at every waypoint and gives the "arrived" pat at the last one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from gigi.guider.types import Landmark
from gigi.guider.vision.taxonomy import GUIDER_CLASSES, normalize_label


@dataclass
class Destination:
    name: str
    kind: str  # marker | object | text
    ident: str
    arrive_m: float = 1.0

    def matches(self, lm: Landmark) -> bool:
        if lm.kind != self.kind:
            return False
        if self.kind == "text":
            return self.ident.lower() in lm.ident.lower()
        return lm.ident == self.ident

    def to_dict(self) -> dict:
        return {"name": self.name, "kind": self.kind, "id": self.ident, "arrive_m": self.arrive_m}


@dataclass
class Route:
    name: str
    waypoints: list[Destination] = field(default_factory=list)
    index: int = 0

    @property
    def current(self) -> Optional[Destination]:
        return self.waypoints[self.index] if self.index < len(self.waypoints) else None

    @property
    def is_last(self) -> bool:
        return self.index >= len(self.waypoints) - 1

    def advance(self) -> Optional[Destination]:
        self.index += 1
        return self.current

    def to_dict(self) -> dict:
        return {"name": self.name, "index": self.index,
                "waypoints": [w.to_dict() for w in self.waypoints]}


def _dest_from_spec(name: str, spec: dict) -> Destination:
    arrive = float(spec.get("arrive_m", 1.0))
    if "marker" in spec:
        return Destination(name, "marker", str(spec["marker"]), arrive)
    if "object" in spec:
        return Destination(name, "object", normalize_label(str(spec["object"])), arrive)
    if "text" in spec:
        return Destination(name, "text", str(spec["text"]), arrive)
    raise ValueError(f"destination {name!r} needs marker, object or text")


_OBJECT_WORDS = {
    "exit": "exit_sign", "way out": "exit_sign", "the exit": "exit_sign", "lift": "elevator",
    "seat": "bench", "somewhere to sit": "bench", "a chair": "chair", "stairs": "stairs",
    "staircase": "stairs", "crossing": "crosswalk", "crosswalk": "crosswalk",
}


def resolve_destination(phrase: str, configured: dict) -> Optional[Route]:
    """Turn "room 201", "the elevator", "marker 3" or a configured name into a route."""
    p = phrase.lower().strip().rstrip(".?!")
    p = re.sub(r"^(the|a|an|to)\s+", "", p)
    # 1) configured destinations / routes (exact or contained name)
    for name, spec in configured.items():
        n = name.lower()
        if n == p or n in p or p in n:
            if isinstance(spec, dict) and "route" in spec:
                wps = [_dest_from_spec(f"{name} {i + 1}", s) for i, s in enumerate(spec["route"])]
                if wps:
                    wps[-1].name = name
                return Route(name, wps)
            return Route(name, [_dest_from_spec(name, spec)])
    # 2) marker N
    m = re.search(r"marker\s*(\d+)", p)
    if m:
        return Route(f"marker {m.group(1)}", [Destination(f"marker {m.group(1)}", "marker", m.group(1))])
    # 3) room numbers / sign text
    m = re.search(r"(room|gate|office|suite|platform)\s*([a-z]?\d+[a-z]?)", p)
    if m:
        return Route(f"{m.group(1)} {m.group(2)}", [Destination(f"{m.group(1)} {m.group(2)}", "text", m.group(2))])
    # 4) object classes
    for word, cls in _OBJECT_WORDS.items():
        if word in p:
            return Route(p, [Destination(p, "object", cls, 1.5)])
    label = normalize_label(p)
    if label in GUIDER_CLASSES:
        return Route(p, [Destination(p, "object", label, 1.5)])
    for cls in GUIDER_CLASSES:
        if cls.replace("_", " ") in p:
            return Route(p, [Destination(p, "object", cls, 1.5)])
    return None
