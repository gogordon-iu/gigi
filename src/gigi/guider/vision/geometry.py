"""
Camera geometry: turns pixels and depth into metres on the ground.

The camera is mounted ``mount_height_m`` above the ground and pitched down by
``tilt_deg``. With that model we can:

* get each pixel's bearing (left/right angle),
* estimate distance to anything standing on the ground from the bottom edge
  of its box (works with a plain webcam - no depth needed),
* convert a depth image into forward / lateral / height coordinates and find
  the nearest obstacle in the left, centre and right walking corridors, plus
  drop-offs (points below ground level such as curbs and steps).
"""

from __future__ import annotations

import math
from typing import Optional

import cv2
import numpy as np

from gigi.guider.config import CameraConfig, SafetyConfig
from gigi.guider.types import PathSectors


class CameraGeometry:
    def __init__(self, cam: CameraConfig, width: int, height: int):
        self.w, self.h = width, height
        self.f = (width / 2.0) / math.tan(math.radians(cam.hfov_deg) / 2.0)
        self.cx, self.cy = width / 2.0, height / 2.0
        self.tilt = math.radians(cam.tilt_deg)
        self.mount_h = cam.mount_height_m

    # -- single pixels ------------------------------------------------------
    def bearing_deg(self, u: float) -> float:
        return math.degrees(math.atan((u - self.cx) / self.f))

    def ground_distance(self, v: float) -> Optional[float]:
        """Forward distance to the ground point seen at image row ``v``."""
        below = self.tilt + math.atan((v - self.cy) / self.f)
        if below <= math.radians(1.0):
            return None  # at or above the horizon
        return self.mount_h / math.tan(below)

    def size_distance(self, real_height_m: float, pixel_height: float) -> Optional[float]:
        if pixel_height < 4:
            return None
        return real_height_m * self.f / pixel_height

    # -- whole images ---------------------------------------------------------
    def ground_depth_map(self) -> np.ndarray:
        """Optical-axis depth (m) the floor would have at every pixel (8 m cap)."""
        v = (np.arange(self.h, dtype=np.float32) - self.cy) / self.f
        denom = math.sin(self.tilt) + v * math.cos(self.tilt)
        z = np.where(denom > 1e-3, self.mount_h / np.maximum(denom, 1e-3), 8.0)
        return np.repeat(np.minimum(z, 8.0)[:, None], self.w, axis=1).astype(np.float32)

    def to_world(self, depth: np.ndarray, step: int = 8):
        """Sub-sample a depth image to (forward, lateral, height) arrays in metres."""
        d = depth[::step, ::step]
        hh, ww = d.shape
        us = (np.arange(ww) * step - self.cx) / self.f
        vs = (np.arange(hh) * step - self.cy) / self.f
        x = us[None, :] * d
        y = vs[:, None] * d
        fwd = d * math.cos(self.tilt) - y * math.sin(self.tilt)
        down = d * math.sin(self.tilt) + y * math.cos(self.tilt)
        height = self.mount_h - down
        valid = (d > 0.15) & (d < 10.0)
        return fwd, x, height, valid

    def analyze_depth(self, depth: np.ndarray, safety: SafetyConfig) -> tuple[PathSectors, Optional[float]]:
        """Nearest obstacle per corridor sector and nearest drop-off (m) ahead."""
        if depth.shape[:2] != (self.h, self.w):
            depth = cv2.resize(depth, (self.w, self.h), interpolation=cv2.INTER_NEAREST)
        fwd, lat, height, valid = self.to_world(depth)
        half = safety.corridor_width_m / 2.0
        obstacle = valid & (height > 0.12) & (height < 2.0) & (fwd > 0.05)
        sectors = PathSectors(has_depth=True)
        bounds = {"left": (-3 * half, -half), "center": (-half, half), "right": (half, 3 * half)}
        for name, (lo, hi) in bounds.items():
            m = obstacle & (lat >= lo) & (lat < hi)
            if np.count_nonzero(m) >= 4:
                setattr(sectors, name, float(np.percentile(fwd[m], 5)))
        # Points below ground level = curb / step down. The camera sees the lower
        # ground *beyond* the edge; by similar triangles the edge itself is at
        # fwd * mount_h / (mount_h - height).
        edge = fwd * self.mount_h / np.maximum(self.mount_h - height, 1e-3)
        drop = valid & (height < -safety.dropoff_jump_m) & (np.abs(lat) < half) & (edge < 3.0)
        dropoff = None
        if np.count_nonzero(drop) >= 6:
            dropoff = float(np.percentile(edge[drop], 5))
        return sectors, dropoff

    def sectors_from_detections(self, detections, safety: SafetyConfig,
                                obstacle_labels: set[str]) -> PathSectors:
        """Monocular fallback: build corridor sectors from boxes + distances."""
        sectors = PathSectors(has_depth=False)
        half = safety.corridor_width_m / 2.0
        for d in detections:
            if d.label not in obstacle_labels or d.distance_m is None:
                continue
            x1, _, x2, _ = d.box
            l1 = d.distance_m * (x1 - self.cx) / self.f
            l2 = d.distance_m * (x2 - self.cx) / self.f
            for name, (lo, hi) in {"left": (-3 * half, -half), "center": (-half, half),
                                   "right": (half, 3 * half)}.items():
                if l2 >= lo and l1 < hi:
                    setattr(sectors, name, min(getattr(sectors, name), d.distance_m))
        return sectors
