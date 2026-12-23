"""Parametric facial rig, emotion/viseme presets, and spring-damper animator.

This module is pure Python + standard library (zero GUI dependencies) so it can
be imported cleanly in headless tests, background planners, and both desktop
and Orange Pi 5 Pro robot runtimes.

Design principles:
- Cute, semi-human proportions inspired by Moxie, Haru, and Pixar characters.
- Independent left/right eye and eyebrow channels enable authentic asymmetric
  expressions (``curious``, ``smug``, ``confused``, ``playful`` wink).
- Emotion and viseme layers co-blend so Gigi can speak while smiling, frowning,
  smirking, or looking surprised.
- Critically-damped / slightly bouncy second-order spring-damper physics plus
  autonomous blinking, micro-saccades, breathing, and emotion-driven tremor
  keep the face feeling alive without uncanny stiffness.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, fields
import math
import random
import threading
import time
from typing import Any, Mapping


# --- Parameter bounds (all FaceParams fields stay finite and clamped) ---

PARAM_BOUNDS: dict[str, tuple[float, float]] = {
    # Gaze & head posture
    "gaze_x": (-1.0, 1.0),
    "gaze_y": (-1.0, 1.0),
    "head_tilt": (-1.0, 1.0),
    "head_bob_y": (-1.0, 1.0),
    # Independent eyes
    "left_eye_open": (0.0, 1.3),
    "right_eye_open": (0.0, 1.3),
    "left_upper_lid": (0.0, 1.0),
    "right_upper_lid": (0.0, 1.0),
    "left_upper_lid_tilt": (-1.0, 1.0),
    "right_upper_lid_tilt": (-1.0, 1.0),
    "left_lower_lid": (0.0, 1.0),
    "right_lower_lid": (0.0, 1.0),
    "left_happy_arc": (0.0, 1.0),
    "right_happy_arc": (0.0, 1.0),
    "pupil_scale": (0.55, 1.35),
    "eye_scale": (0.85, 1.18),
    "sparkle": (0.0, 1.0),
    "tear_sheen": (0.0, 1.0),
    "tremor": (0.0, 1.0),
    # Independent eyebrows
    "left_brow_y": (-1.0, 1.0),
    "right_brow_y": (-1.0, 1.0),
    "left_brow_inner_tilt": (-1.0, 1.0),
    "right_brow_inner_tilt": (-1.0, 1.0),
    "left_brow_outer_tilt": (-1.0, 1.0),
    "right_brow_outer_tilt": (-1.0, 1.0),
    "left_brow_arch": (-1.0, 1.0),
    "right_brow_arch": (-1.0, 1.0),
    "brow_furrow": (0.0, 1.0),
    # Stylized semi-human nose
    "nose_scrunch": (0.0, 1.0),
    "nose_blush": (0.0, 1.0),
    # Mouth (emotion base)
    "mouth_smile": (-1.0, 1.0),
    "mouth_open": (0.0, 1.0),
    "mouth_width": (0.55, 1.35),
    "mouth_skew": (-1.0, 1.0),
    "mouth_round": (0.0, 1.0),
    "mouth_wave": (0.0, 1.0),
    "mouth_upper_teeth": (0.0, 1.0),
    "mouth_tongue": (0.0, 1.0),
    "mouth_lip_tuck": (0.0, 1.0),
    "mouth_dimple": (0.0, 1.0),
    # Viseme overlay layer
    "viseme_weight": (0.0, 1.0),
    "viseme_open": (0.0, 1.0),
    "viseme_width": (0.5, 1.35),
    "viseme_round": (0.0, 1.0),
    "viseme_teeth": (0.0, 1.0),
    "viseme_tongue": (0.0, 1.0),
    "viseme_lip_tuck": (0.0, 1.0),
    "viseme_closed_press": (0.0, 1.0),
    # Character traits & ambient mood
    "blush": (0.0, 1.0),
    "blush_intensity": (0.0, 1.0),
    "freckles": (0.0, 1.0),
    "sweat_drop": (0.0, 1.0),
    "bg_warmth": (-1.0, 1.0),
}


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return 0.0 if lo <= 0.0 <= hi else lo
    if val < lo:
        return lo
    if val > hi:
        return hi
    return float(val)


@dataclass
class FaceParams:
    """Complete continuous parameter vector describing one facial pose."""

    # Gaze & posture
    gaze_x: float = 0.0
    gaze_y: float = 0.0
    head_tilt: float = 0.0
    head_bob_y: float = 0.0

    # Eyes (left = viewer's left, right = viewer's right)
    left_eye_open: float = 1.0
    right_eye_open: float = 1.0
    left_upper_lid: float = 0.0
    right_upper_lid: float = 0.0
    left_upper_lid_tilt: float = 0.0
    right_upper_lid_tilt: float = 0.0
    left_lower_lid: float = 0.0
    right_lower_lid: float = 0.0
    left_happy_arc: float = 0.0
    right_happy_arc: float = 0.0
    pupil_scale: float = 1.0
    eye_scale: float = 1.0
    sparkle: float = 0.12
    tear_sheen: float = 0.0
    tremor: float = 0.0

    # Eyebrows
    left_brow_y: float = 0.05
    right_brow_y: float = 0.05
    left_brow_inner_tilt: float = 0.0
    right_brow_inner_tilt: float = 0.0
    left_brow_outer_tilt: float = 0.0
    right_brow_outer_tilt: float = 0.0
    left_brow_arch: float = 0.12
    right_brow_arch: float = 0.12
    brow_furrow: float = 0.0

    # Nose
    nose_scrunch: float = 0.0
    nose_blush: float = 0.25

    # Mouth (emotion layer)
    mouth_smile: float = 0.28
    mouth_open: float = 0.0
    mouth_width: float = 0.94
    mouth_skew: float = 0.0
    mouth_round: float = 0.0
    mouth_wave: float = 0.0
    mouth_upper_teeth: float = 0.0
    mouth_tongue: float = 0.0
    mouth_lip_tuck: float = 0.0
    mouth_dimple: float = 0.12

    # Viseme layer (co-blends with emotion mouth)
    viseme_weight: float = 0.0
    viseme_open: float = 0.0
    viseme_width: float = 1.0
    viseme_round: float = 0.0
    viseme_teeth: float = 0.0
    viseme_tongue: float = 0.0
    viseme_lip_tuck: float = 0.0
    viseme_closed_press: float = 0.0

    # Character traits & mood
    blush: float = 0.18
    blush_intensity: float = 0.72
    freckles: float = 0.55
    sweat_drop: float = 0.0
    bg_warmth: float = 0.0

    def clamp(self) -> "FaceParams":
        """Clamp every parameter in-place to its safe domain and return self."""
        for name, (lo, hi) in PARAM_BOUNDS.items():
            setattr(self, name, _clamp(float(getattr(self, name)), lo, hi))
        return self

    def copy(self) -> "FaceParams":
        """Return a shallow value copy of this parameter vector."""
        return dataclasses.replace(self)

    def as_dict(self) -> dict[str, float]:
        """Return a plain dict copy of all parameters."""
        return {f.name: float(getattr(self, f.name)) for f in fields(self)}


_PARAM_NAMES: tuple[str, ...] = tuple(f.name for f in fields(FaceParams))
_NEUTRAL_PARAMS = FaceParams().clamp()
_VISEME_FIELD_NAMES = frozenset(
    name for name in _PARAM_NAMES if name.startswith("viseme_")
)


def _preset(**overrides: float) -> dict[str, float]:
    """Build a complete clamped emotion preset dictionary relative to neutral."""
    base = _NEUTRAL_PARAMS.as_dict()
    for k, v in overrides.items():
        if k not in PARAM_BOUNDS:
            raise KeyError(f"Unknown FaceParams field in preset: {k!r}")
        lo, hi = PARAM_BOUNDS[k]
        base[k] = _clamp(float(v), lo, hi)
    return base


# --- 18 Distinct Cute Semi-Human Emotion Presets ---

EMOTION_PRESETS: dict[str, dict[str, float]] = {
    "neutral": _preset(
        gaze_x=0.0,
        gaze_y=0.0,
        head_tilt=0.0,
        left_eye_open=1.0,
        right_eye_open=1.0,
        left_brow_y=0.06,
        right_brow_y=0.06,
        left_brow_arch=0.14,
        right_brow_arch=0.14,
        pupil_scale=1.0,
        sparkle=0.10,
        mouth_smile=0.30,
        mouth_open=0.0,
        mouth_width=0.92,
        mouth_dimple=0.18,
        blush=0.34,
        nose_blush=0.32,
        bg_warmth=0.08,
    ),
    "happy": _preset(
        left_eye_open=1.02,
        right_eye_open=1.02,
        left_lower_lid=0.42,
        right_lower_lid=0.42,
        left_brow_y=0.28,
        right_brow_y=0.28,
        left_brow_arch=0.34,
        right_brow_arch=0.34,
        pupil_scale=1.10,
        sparkle=0.58,
        mouth_smile=0.92,
        mouth_open=0.26,
        mouth_width=1.14,
        mouth_upper_teeth=0.55,
        mouth_tongue=0.28,
        mouth_dimple=0.78,
        blush=0.72,
        nose_blush=0.42,
        bg_warmth=0.42,
    ),
    "excited": _preset(
        head_bob_y=-0.18,
        left_eye_open=1.20,
        right_eye_open=1.20,
        left_lower_lid=0.24,
        right_lower_lid=0.24,
        left_brow_y=0.68,
        right_brow_y=0.68,
        left_brow_arch=0.58,
        right_brow_arch=0.58,
        pupil_scale=1.22,
        eye_scale=1.08,
        sparkle=0.95,
        mouth_smile=0.98,
        mouth_open=0.68,
        mouth_width=1.22,
        mouth_upper_teeth=0.85,
        mouth_tongue=0.78,
        mouth_dimple=0.82,
        blush=0.82,
        nose_blush=0.48,
        bg_warmth=0.68,
    ),
    "sad": _preset(
        gaze_x=0.0,
        gaze_y=0.28,
        head_tilt=-0.16,
        head_bob_y=0.18,
        left_eye_open=0.84,
        right_eye_open=0.84,
        left_upper_lid=0.26,
        right_upper_lid=0.26,
        left_upper_lid_tilt=-0.62,
        right_upper_lid_tilt=-0.62,
        left_lower_lid=0.16,
        right_lower_lid=0.16,
        left_brow_y=0.14,
        right_brow_y=0.14,
        left_brow_inner_tilt=0.88,
        right_brow_inner_tilt=0.88,
        left_brow_outer_tilt=-0.52,
        right_brow_outer_tilt=-0.52,
        left_brow_arch=-0.12,
        right_brow_arch=-0.12,
        pupil_scale=0.94,
        sparkle=0.22,
        tear_sheen=0.80,
        mouth_smile=-0.82,
        mouth_open=0.06,
        mouth_width=0.78,
        mouth_dimple=0.0,
        blush=0.05,
        nose_blush=0.38,
        bg_warmth=-0.65,
    ),
    "curious": _preset(
        gaze_x=0.20,
        gaze_y=-0.10,
        head_tilt=0.58,
        left_eye_open=1.14,
        right_eye_open=0.96,
        left_upper_lid=0.0,
        right_upper_lid=0.10,
        left_brow_y=0.62,
        right_brow_y=-0.22,
        left_brow_inner_tilt=0.20,
        right_brow_inner_tilt=-0.28,
        left_brow_arch=0.58,
        right_brow_arch=-0.06,
        pupil_scale=1.22,
        sparkle=0.46,
        mouth_smile=0.18,
        mouth_open=0.26,
        mouth_width=0.64,
        mouth_round=0.60,
        mouth_skew=0.48,
        mouth_dimple=0.0,
        blush=0.32,
        bg_warmth=0.18,
    ),
    "surprised": _preset(
        head_bob_y=-0.26,
        left_eye_open=1.26,
        right_eye_open=1.26,
        left_brow_y=0.92,
        right_brow_y=0.92,
        left_brow_inner_tilt=0.18,
        right_brow_inner_tilt=0.18,
        left_brow_arch=0.74,
        right_brow_arch=0.74,
        pupil_scale=0.80,
        eye_scale=1.10,
        sparkle=0.55,
        mouth_smile=-0.05,
        mouth_open=0.74,
        mouth_width=0.66,
        mouth_round=0.90,
        mouth_tongue=0.22,
        mouth_dimple=0.0,
        blush=0.28,
        bg_warmth=0.18,
    ),
    "smug": _preset(
        gaze_x=0.34,
        gaze_y=0.02,
        head_tilt=-0.34,
        left_eye_open=0.94,
        right_eye_open=0.94,
        left_upper_lid=0.42,
        right_upper_lid=0.34,
        left_upper_lid_tilt=0.36,
        right_upper_lid_tilt=0.12,
        left_lower_lid=0.16,
        right_lower_lid=0.22,
        left_brow_y=-0.28,
        right_brow_y=0.54,
        left_brow_inner_tilt=-0.42,
        right_brow_inner_tilt=0.08,
        left_brow_outer_tilt=-0.08,
        right_brow_outer_tilt=-0.12,
        left_brow_arch=-0.18,
        right_brow_arch=0.58,
        pupil_scale=0.94,
        sparkle=0.14,
        mouth_smile=0.66,
        mouth_open=0.0,
        mouth_width=1.00,
        mouth_skew=0.96,
        mouth_dimple=0.90,
        blush=0.36,
        bg_warmth=0.25,
    ),
    "shy": _preset(
        gaze_x=-0.38,
        gaze_y=0.34,
        head_tilt=0.42,
        head_bob_y=0.12,
        left_eye_open=0.92,
        right_eye_open=0.92,
        left_upper_lid=0.26,
        right_upper_lid=0.26,
        left_upper_lid_tilt=-0.28,
        right_upper_lid_tilt=-0.28,
        left_lower_lid=0.18,
        right_lower_lid=0.18,
        left_brow_y=0.22,
        right_brow_y=0.22,
        left_brow_inner_tilt=0.50,
        right_brow_inner_tilt=0.50,
        left_brow_outer_tilt=-0.26,
        right_brow_outer_tilt=-0.26,
        left_brow_arch=0.10,
        right_brow_arch=0.10,
        pupil_scale=1.12,
        sparkle=0.36,
        mouth_smile=0.28,
        mouth_open=0.0,
        mouth_width=0.72,
        mouth_wave=0.46,
        mouth_dimple=0.18,
        blush=0.96,
        blush_intensity=0.95,
        nose_blush=0.58,
        sweat_drop=0.52,
        bg_warmth=0.32,
    ),
    "afraid": _preset(
        gaze_x=-0.10,
        gaze_y=-0.05,
        head_bob_y=0.14,
        left_eye_open=1.22,
        right_eye_open=1.22,
        left_upper_lid=0.0,
        right_upper_lid=0.0,
        left_upper_lid_tilt=-0.24,
        right_upper_lid_tilt=-0.24,
        left_lower_lid=0.10,
        right_lower_lid=0.10,
        left_brow_y=0.68,
        right_brow_y=0.68,
        left_brow_inner_tilt=0.92,
        right_brow_inner_tilt=0.92,
        left_brow_outer_tilt=-0.42,
        right_brow_outer_tilt=-0.42,
        left_brow_arch=0.22,
        right_brow_arch=0.22,
        pupil_scale=0.60,
        eye_scale=1.09,
        sparkle=0.0,
        tear_sheen=0.48,
        tremor=0.68,
        mouth_smile=-0.82,
        mouth_open=0.58,
        mouth_width=0.92,
        mouth_wave=0.82,
        mouth_upper_teeth=0.72,
        mouth_dimple=0.0,
        blush=0.0,
        nose_blush=0.08,
        sweat_drop=0.42,
        bg_warmth=-0.86,
    ),
    "angry": _preset(
        left_eye_open=0.96,
        right_eye_open=0.96,
        left_upper_lid=0.36,
        right_upper_lid=0.36,
        left_upper_lid_tilt=0.62,
        right_upper_lid_tilt=0.62,
        left_lower_lid=0.26,
        right_lower_lid=0.26,
        left_brow_y=-0.46,
        right_brow_y=-0.46,
        left_brow_inner_tilt=-0.95,
        right_brow_inner_tilt=-0.95,
        left_brow_outer_tilt=0.46,
        right_brow_outer_tilt=0.46,
        left_brow_arch=-0.22,
        right_brow_arch=-0.22,
        brow_furrow=0.92,
        nose_scrunch=0.38,
        pupil_scale=0.78,
        sparkle=0.0,
        mouth_smile=-0.92,
        mouth_open=0.40,
        mouth_width=1.06,
        mouth_upper_teeth=0.94,
        mouth_dimple=0.0,
        blush=0.44,
        nose_blush=0.26,
        bg_warmth=0.22,
    ),
    "confused": _preset(
        gaze_x=-0.22,
        gaze_y=-0.10,
        head_tilt=-0.48,
        left_eye_open=0.92,
        right_eye_open=1.12,
        left_lower_lid=0.26,
        right_lower_lid=0.0,
        left_upper_lid=0.16,
        right_upper_lid=0.0,
        left_brow_y=-0.26,
        right_brow_y=0.58,
        left_brow_inner_tilt=-0.45,
        right_brow_inner_tilt=0.42,
        left_brow_arch=-0.15,
        right_brow_arch=0.50,
        pupil_scale=0.98,
        sparkle=0.12,
        mouth_smile=-0.16,
        mouth_open=0.0,
        mouth_width=0.82,
        mouth_wave=0.84,
        mouth_skew=-0.48,
        mouth_dimple=0.0,
        blush=0.10,
        bg_warmth=-0.15,
    ),
    "thinking": _preset(
        gaze_x=0.50,
        gaze_y=-0.60,
        head_tilt=0.28,
        left_eye_open=0.96,
        right_eye_open=1.06,
        left_upper_lid=0.16,
        right_upper_lid=0.02,
        left_brow_y=-0.16,
        right_brow_y=0.56,
        left_brow_inner_tilt=-0.36,
        right_brow_inner_tilt=0.16,
        left_brow_arch=-0.04,
        right_brow_arch=0.46,
        pupil_scale=0.96,
        sparkle=0.20,
        mouth_smile=0.06,
        mouth_open=0.10,
        mouth_width=0.64,
        mouth_skew=0.56,
        mouth_round=0.42,
        mouth_dimple=0.0,
        blush=0.18,
        bg_warmth=-0.06,
    ),
    "sleepy": _preset(
        gaze_x=0.0,
        gaze_y=0.22,
        head_tilt=0.20,
        head_bob_y=0.20,
        left_eye_open=0.78,
        right_eye_open=0.78,
        left_upper_lid=0.66,
        right_upper_lid=0.66,
        left_upper_lid_tilt=-0.18,
        right_upper_lid_tilt=-0.18,
        left_lower_lid=0.16,
        right_lower_lid=0.16,
        left_brow_y=-0.28,
        right_brow_y=-0.28,
        left_brow_inner_tilt=0.24,
        right_brow_inner_tilt=0.24,
        left_brow_arch=-0.12,
        right_brow_arch=-0.12,
        pupil_scale=0.92,
        sparkle=0.0,
        mouth_smile=0.02,
        mouth_open=0.18,
        mouth_width=0.64,
        mouth_round=0.56,
        mouth_dimple=0.0,
        blush=0.14,
        bg_warmth=-0.32,
    ),
    "proud": _preset(
        head_bob_y=-0.12,
        head_tilt=-0.12,
        left_happy_arc=0.98,
        right_happy_arc=0.98,
        left_lower_lid=0.45,
        right_lower_lid=0.45,
        left_brow_y=0.48,
        right_brow_y=0.48,
        left_brow_arch=0.46,
        right_brow_arch=0.46,
        mouth_smile=0.92,
        mouth_open=0.04,
        mouth_width=1.08,
        mouth_dimple=0.90,
        blush=0.68,
        nose_blush=0.40,
        bg_warmth=0.58,
    ),
    "love": _preset(
        head_tilt=0.22,
        left_eye_open=1.08,
        right_eye_open=1.08,
        left_lower_lid=0.24,
        right_lower_lid=0.24,
        left_brow_y=0.38,
        right_brow_y=0.38,
        left_brow_inner_tilt=0.26,
        right_brow_inner_tilt=0.26,
        left_brow_arch=0.42,
        right_brow_arch=0.42,
        pupil_scale=1.32,
        eye_scale=1.06,
        sparkle=1.0,
        mouth_smile=0.80,
        mouth_open=0.0,
        mouth_width=0.98,
        mouth_dimple=0.64,
        blush=0.92,
        blush_intensity=0.92,
        nose_blush=0.52,
        bg_warmth=0.72,
    ),
    "disgusted": _preset(
        head_tilt=-0.18,
        left_eye_open=0.90,
        right_eye_open=0.90,
        left_upper_lid=0.40,
        right_upper_lid=0.40,
        left_upper_lid_tilt=0.34,
        right_upper_lid_tilt=0.34,
        left_lower_lid=0.56,
        right_lower_lid=0.56,
        left_brow_y=-0.30,
        right_brow_y=-0.12,
        left_brow_inner_tilt=-0.76,
        right_brow_inner_tilt=-0.54,
        left_brow_arch=-0.20,
        right_brow_arch=0.14,
        brow_furrow=0.72,
        nose_scrunch=0.96,
        pupil_scale=0.86,
        sparkle=0.0,
        mouth_smile=-0.64,
        mouth_open=0.24,
        mouth_width=0.88,
        mouth_skew=-0.68,
        mouth_wave=0.34,
        mouth_upper_teeth=0.50,
        mouth_dimple=0.0,
        blush=0.04,
        bg_warmth=-0.42,
    ),
    "playful": _preset(
        gaze_x=-0.10,
        gaze_y=-0.04,
        head_tilt=0.38,
        left_eye_open=1.08,
        right_eye_open=1.0,
        left_happy_arc=0.0,
        right_happy_arc=1.0,
        left_lower_lid=0.12,
        right_lower_lid=0.45,
        left_brow_y=0.36,
        right_brow_y=0.18,
        left_brow_arch=0.44,
        right_brow_arch=0.26,
        pupil_scale=1.14,
        sparkle=0.82,
        mouth_smile=0.86,
        mouth_open=0.36,
        mouth_width=1.06,
        mouth_skew=0.34,
        mouth_tongue=0.76,
        mouth_dimple=0.58,
        blush=0.68,
        nose_blush=0.40,
        bg_warmth=0.48,
    ),
    "listening": _preset(
        head_tilt=0.20,
        left_eye_open=1.10,
        right_eye_open=1.10,
        left_brow_y=0.30,
        right_brow_y=0.30,
        left_brow_arch=0.30,
        right_brow_arch=0.30,
        pupil_scale=1.14,
        sparkle=0.34,
        mouth_smile=0.38,
        mouth_open=0.0,
        mouth_width=0.90,
        mouth_dimple=0.26,
        blush=0.28,
        nose_blush=0.28,
        bg_warmth=0.16,
    ),
}

EMOTION_NAMES: tuple[str, ...] = tuple(EMOTION_PRESETS.keys())

EMOTION_ALIASES: dict[str, str] = {
    "idle": "neutral",
    "calm": "neutral",
    "smile": "happy",
    "cheerful": "happy",
    "glad": "happy",
    "joy": "excited",
    "delighted": "excited",
    "ecstatic": "excited",
    "scared": "afraid",
    "fear": "afraid",
    "fearful": "afraid",
    "nervous": "afraid",
    "anxious": "afraid",
    "wink": "playful",
    "cheeky": "playful",
    "silly": "playful",
    "embarrassed": "shy",
    "bashful": "shy",
    "blush": "shy",
    "shocked": "surprised",
    "amazed": "surprised",
    "astonished": "surprised",
    "wow": "surprised",
    "bored": "sleepy",
    "tired": "sleepy",
    "drowsy": "sleepy",
    "mischievous": "smug",
    "sly": "smug",
    "confident": "smug",
    "worried": "sad",
    "upset": "sad",
    "unhappy": "sad",
    "adoring": "love",
    "affectionate": "love",
    "sceptical": "confused",
    "skeptical": "confused",
    "puzzled": "confused",
    "mad": "angry",
    "frustrated": "angry",
    "annoyed": "angry",
    "yuck": "disgusted",
    "gross": "disgusted",
    "attentive": "listening",
    "curiosity": "curious",
    "pondering": "thinking",
    "thoughtful": "thinking",
    "beaming": "proud",
}


# --- 10 Preston Blair / Oculus-inspired phonetic visemes ---

VISEME_SHAPES: dict[str, dict[str, float]] = {
    "SIL": {
        "viseme_weight": 0.0,
        "viseme_open": 0.0,
        "viseme_width": 1.0,
        "viseme_round": 0.0,
        "viseme_teeth": 0.0,
        "viseme_tongue": 0.0,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 0.0,
    },
    "MBP": {
        "viseme_weight": 1.0,
        "viseme_open": 0.0,
        "viseme_width": 0.90,
        "viseme_round": 0.0,
        "viseme_teeth": 0.0,
        "viseme_tongue": 0.0,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 1.0,
    },
    "FV": {
        "viseme_weight": 1.0,
        "viseme_open": 0.24,
        "viseme_width": 0.96,
        "viseme_round": 0.0,
        "viseme_teeth": 1.0,
        "viseme_tongue": 0.0,
        "viseme_lip_tuck": 1.0,
        "viseme_closed_press": 0.0,
    },
    "TH": {
        "viseme_weight": 1.0,
        "viseme_open": 0.36,
        "viseme_width": 0.96,
        "viseme_round": 0.0,
        "viseme_teeth": 0.55,
        "viseme_tongue": 1.0,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 0.0,
    },
    "SZ": {
        "viseme_weight": 1.0,
        "viseme_open": 0.22,
        "viseme_width": 1.14,
        "viseme_round": 0.0,
        "viseme_teeth": 0.95,
        "viseme_tongue": 0.10,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 0.0,
    },
    "EE": {
        "viseme_weight": 1.0,
        "viseme_open": 0.38,
        "viseme_width": 1.28,
        "viseme_round": 0.0,
        "viseme_teeth": 0.85,
        "viseme_tongue": 0.28,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 0.0,
    },
    "IH": {
        "viseme_weight": 1.0,
        "viseme_open": 0.48,
        "viseme_width": 1.02,
        "viseme_round": 0.08,
        "viseme_teeth": 0.52,
        "viseme_tongue": 0.38,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 0.0,
    },
    "AA": {
        "viseme_weight": 1.0,
        "viseme_open": 0.88,
        "viseme_width": 1.04,
        "viseme_round": 0.14,
        "viseme_teeth": 0.45,
        "viseme_tongue": 0.78,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 0.0,
    },
    "OH": {
        "viseme_weight": 1.0,
        "viseme_open": 0.68,
        "viseme_width": 0.66,
        "viseme_round": 0.88,
        "viseme_teeth": 0.08,
        "viseme_tongue": 0.32,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 0.0,
    },
    "OO": {
        "viseme_weight": 1.0,
        "viseme_open": 0.38,
        "viseme_width": 0.48,
        "viseme_round": 1.0,
        "viseme_teeth": 0.0,
        "viseme_tongue": 0.08,
        "viseme_lip_tuck": 0.0,
        "viseme_closed_press": 0.0,
    },
}

VISEME_NAMES: tuple[str, ...] = tuple(VISEME_SHAPES.keys())

_LEGACY_VISEME_MAP: dict[str, tuple[str, float]] = {
    "1": ("SIL", 0.0),
    "2": ("IH", 0.48),
    "3": ("OH", 0.72),
    "4": ("AA", 0.96),
}


def resolve_emotion(name: str) -> str:
    """Resolve an emotion name or alias to a canonical preset key."""
    key = str(name).strip().lower()
    if key in EMOTION_PRESETS:
        return key
    if key in EMOTION_ALIASES:
        return EMOTION_ALIASES[key]
    raise KeyError(
        f"Unknown emotion {name!r}. Valid emotions: {', '.join(EMOTION_NAMES)}"
    )


def resolve_viseme(viseme: str | int, openness: float = 1.0) -> tuple[str, float]:
    """Resolve a viseme name, ``NAME:OPENNESS`` token, or legacy ``1..4`` ID."""
    raw = str(viseme).strip()
    if ":" in raw:
        name_part, open_part = raw.split(":", 1)
        raw = name_part.strip()
        try:
            openness = float(open_part.strip())
        except ValueError:
            pass
    if raw in _LEGACY_VISEME_MAP:
        mapped_name, default_open = _LEGACY_VISEME_MAP[raw]
        return mapped_name, _clamp(default_open * openness, 0.0, 1.0)
    key = raw.upper()
    if key not in VISEME_SHAPES:
        return "SIL", 0.0
    return key, _clamp(float(openness), 0.0, 1.0)


# --- Spring-damper animation engine ---

# Per-category stiffness (omega_n in rad/s). Critically damped: c = 2*omega_n*zeta.
_EYE_FIELDS = frozenset({
    "left_eye_open", "right_eye_open",
    "left_upper_lid", "right_upper_lid",
    "left_upper_lid_tilt", "right_upper_lid_tilt",
    "left_lower_lid", "right_lower_lid",
    "left_happy_arc", "right_happy_arc",
    "pupil_scale", "eye_scale",
})
_GAZE_FIELDS = frozenset({"gaze_x", "gaze_y"})
_BROW_FIELDS = frozenset({
    "left_brow_y", "right_brow_y",
    "left_brow_inner_tilt", "right_brow_inner_tilt",
    "left_brow_outer_tilt", "right_brow_outer_tilt",
    "left_brow_arch", "right_brow_arch",
    "brow_furrow",
})
_SLOW_FIELDS = frozenset({"blush", "blush_intensity", "nose_blush", "bg_warmth", "tear_sheen", "sweat_drop"})


def _spring_params(name: str, transition_scale: float) -> tuple[float, float]:
    """Return (omega_n, zeta) for a parameter channel."""
    if name in _VISEME_FIELD_NAMES:
        # Snappy viseme response with zero mushy lag.
        return 30.0, 0.92
    if name in _GAZE_FIELDS:
        return 20.0 * transition_scale, 0.88
    if name in _EYE_FIELDS:
        return 14.0 * transition_scale, 0.86
    if name in _BROW_FIELDS:
        return 11.5 * transition_scale, 0.78
    if name in _SLOW_FIELDS:
        return 4.5 * transition_scale, 1.0
    if name in ("head_tilt", "head_bob_y"):
        return 6.5 * transition_scale, 0.82
    return 12.0 * transition_scale, 0.82


class FaceAnimator:
    """Thread-safe state machine and spring-damper driver for Gigi's face."""

    def __init__(
        self,
        initial_emotion: str = "neutral",
        autonomous_idle: bool = True,
        seed: int | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._rng = random.Random(seed)
        self.autonomous_idle = autonomous_idle

        resolved = resolve_emotion(initial_emotion)
        self._base_emotion: str = resolved
        self._emotion_weights: dict[str, float] = {resolved: 1.0}
        self._param_overrides: dict[str, float] = {}
        self._gaze_override: tuple[float, float] | None = None
        self._viseme_name: str = "SIL"
        self._viseme_openness: float = 0.0
        self._duration_deadline: float | None = None
        self._revert_emotion: str = "neutral"
        self._transition_scale: float = 1.0

        self.current: FaceParams = self._compute_target().copy()
        self._velocity: dict[str, float] = {name: 0.0 for name in _PARAM_NAMES}

        now = time.monotonic()
        self._clock: float = now
        self._next_blink_time: float = now + self._rng.uniform(2.8, 5.8)
        self._blink_start_time: float | None = None
        self._blink_left: bool = True
        self._blink_right: bool = True
        self._blink_double_pending: bool = False

        self._next_saccade_time: float = now + self._rng.uniform(0.5, 1.2)
        self._saccade_x: float = 0.0
        self._saccade_y: float = 0.0

    # --- Public programmatic control API ---

    def set_emotion(
        self,
        emotion: str,
        intensity: float = 1.0,
        duration: float | None = None,
        transition_s: float = 0.25,
        revert_to: str = "neutral",
    ) -> str:
        """Set a single target emotion scaled by ``intensity`` (0..1.5)."""
        resolved = resolve_emotion(emotion)
        amt = _clamp(float(intensity), 0.0, 1.5)
        with self._lock:
            self._base_emotion = resolved
            if amt >= 0.999 or resolved == "neutral":
                self._emotion_weights = {resolved: max(0.0, amt)}
            else:
                self._emotion_weights = {
                    "neutral": max(0.0, 1.0 - amt),
                    resolved: amt,
                }
            self._param_overrides.clear()
            self._transition_scale = _clamp(0.25 / max(0.04, float(transition_s)), 0.35, 3.0)
            if duration is not None and duration > 0:
                self._duration_deadline = time.monotonic() + float(duration)
                self._revert_emotion = resolve_emotion(revert_to)
            else:
                self._duration_deadline = None
        return resolved

    def blend_emotions(
        self,
        weights: Mapping[str, float],
        transition_s: float = 0.25,
        duration: float | None = None,
        revert_to: str = "neutral",
    ) -> dict[str, float]:
        """Blend multiple named emotions proportionally."""
        clean: dict[str, float] = {}
        for name, w in weights.items():
            val = float(w)
            if not math.isfinite(val) or val <= 0.0:
                continue
            key = resolve_emotion(name)
            clean[key] = clean.get(key, 0.0) + val

        if not clean:
            clean = {"neutral": 1.0}

        with self._lock:
            self._emotion_weights = dict(clean)
            self._base_emotion = max(clean.items(), key=lambda kv: kv[1])[0]
            self._param_overrides.clear()
            self._transition_scale = _clamp(0.25 / max(0.04, float(transition_s)), 0.35, 3.0)
            if duration is not None and duration > 0:
                self._duration_deadline = time.monotonic() + float(duration)
                self._revert_emotion = resolve_emotion(revert_to)
            else:
                self._duration_deadline = None
        return dict(clean)

    def set_valence_arousal(
        self,
        valence: float,
        arousal: float,
        transition_s: float = 0.25,
    ) -> dict[str, float]:
        """Map Russell circumplex (valence -1..1, arousal -1..1) to blended emotions."""
        v = _clamp(float(valence), -1.0, 1.0)
        a = _clamp(float(arousal), -1.0, 1.0)
        weights: dict[str, float] = {}
        neutral_w = max(0.0, 1.0 - math.hypot(v, a) * 1.15)
        if neutral_w > 0.02:
            weights["neutral"] = neutral_w
        if v >= 0.0:
            if a >= 0.0:
                weights["happy"] = v * (1.0 - 0.55 * a) + 0.15 * v
                weights["excited"] = max(0.0, a * (0.4 + 0.6 * v))
            else:
                weights["happy"] = v * 0.65
                weights["sleepy"] = max(0.0, -a * (1.0 - 0.5 * v))
        else:
            nv = -v
            if a >= 0.0:
                weights["angry"] = nv * max(0.0, a) * (0.65 if nv > 0.35 else 0.4)
                weights["afraid"] = nv * max(0.0, a) * 0.45
                weights["surprised"] = max(0.0, a * (1.0 - nv) * 0.8)
            else:
                weights["sad"] = nv * (0.55 + 0.45 * (-a))
                weights["sleepy"] = max(0.0, (-a) * (1.0 - 0.45 * nv))
        return self.blend_emotions(weights, transition_s=transition_s)

    def set_gaze(self, x: float, y: float, smooth: bool = True) -> None:
        """Set explicit normalized gaze direction (x, y in ``-1..1``)."""
        gx = _clamp(float(x), -1.0, 1.0)
        gy = _clamp(float(y), -1.0, 1.0)
        with self._lock:
            self._gaze_override = (gx, gy)
            if not smooth:
                self.current.gaze_x = gx
                self.current.gaze_y = gy
                self._velocity["gaze_x"] = 0.0
                self._velocity["gaze_y"] = 0.0

    def clear_gaze(self) -> None:
        """Release explicit gaze override so the emotion's natural gaze returns."""
        with self._lock:
            self._gaze_override = None

    def set_viseme(self, viseme: str | int, openness: float = 1.0) -> tuple[str, float]:
        """Set active phonetic viseme shape and openness multiplier."""
        name, open_val = resolve_viseme(viseme, openness=openness)
        with self._lock:
            self._viseme_name = name
            self._viseme_openness = open_val
        return name, open_val

    def clear_viseme(self) -> None:
        """Clear active speech viseme so the mouth returns to the active emotion."""
        with self._lock:
            self._viseme_name = "SIL"
            self._viseme_openness = 0.0

    def set_params(self, **overrides: float) -> None:
        """Override individual facial parameters on top of the active emotion."""
        with self._lock:
            for k, v in overrides.items():
                if k not in PARAM_BOUNDS:
                    raise KeyError(f"Unknown face parameter: {k!r}")
                lo, hi = PARAM_BOUNDS[k]
                self._param_overrides[k] = _clamp(float(v), lo, hi)

    def clear_params(self) -> None:
        """Clear all manual parameter overrides."""
        with self._lock:
            self._param_overrides.clear()

    def trigger_blink(self, left: bool = True, right: bool = True) -> None:
        """Trigger a natural fast-close, ease-out-open blink immediately."""
        with self._lock:
            self._blink_start_time = self._clock
            self._blink_left = bool(left)
            self._blink_right = bool(right)
            self._next_blink_time = self._clock + self._rng.uniform(3.0, 5.8)

    def snap_to_target(self) -> FaceParams:
        """Immediately snap current parameters to the exact target (zero lag)."""
        with self._lock:
            target = self._compute_target()
            self.current = target.copy()
            for name in _PARAM_NAMES:
                self._velocity[name] = 0.0
            return self.current.copy()

    def get_state_summary(self) -> dict[str, Any]:
        """Return a snapshot of the animator's high-level state."""
        with self._lock:
            return {
                "emotion": self._base_emotion,
                "weights": dict(self._emotion_weights),
                "viseme": self._viseme_name,
                "viseme_openness": self._viseme_openness,
                "gaze_override": self._gaze_override,
                "autonomous_idle": self.autonomous_idle,
                "has_overrides": bool(self._param_overrides),
            }

    # --- Internal target blending ---

    def _compute_target(self) -> FaceParams:
        neutral = EMOTION_PRESETS["neutral"]
        total_w = sum(self._emotion_weights.values())
        if total_w <= 1e-6:
            blended = dict(neutral)
        elif len(self._emotion_weights) == 1:
            emo, w = next(iter(self._emotion_weights.items()))
            preset = EMOTION_PRESETS[emo]
            if emo == "neutral":
                blended = dict(neutral)
            else:
                # Supports both partial intensity (0..1) and exaggeration (>1.0..1.5)
                # by scaling linearly away from neutral; FaceParams.clamp() bounds it.
                blended = {
                    name: neutral[name] + (preset[name] - neutral[name]) * w
                    for name in _PARAM_NAMES
                }
        elif total_w < 1.0:
            # Partial intensity blends cleanly against neutral.
            rem = 1.0 - total_w
            blended = {}
            for name in _PARAM_NAMES:
                acc = neutral[name] * rem
                for emo, w in self._emotion_weights.items():
                    acc += EMOTION_PRESETS[emo][name] * w
                blended[name] = acc
        else:
            inv = 1.0 / total_w
            blended = {}
            for name in _PARAM_NAMES:
                acc = 0.0
                for emo, w in self._emotion_weights.items():
                    acc += EMOTION_PRESETS[emo][name] * (w * inv)
                blended[name] = acc

        if self._gaze_override is not None:
            blended["gaze_x"] = self._gaze_override[0]
            blended["gaze_y"] = self._gaze_override[1]

        # Apply viseme overlay layer
        v_shape = VISEME_SHAPES.get(self._viseme_name, VISEME_SHAPES["SIL"])
        if self._viseme_name != "SIL" and self._viseme_openness > 0.01:
            scale = self._viseme_openness
            # Weight drives blend between pure emotional mouth and phonetic viseme.
            blended["viseme_weight"] = _clamp(
                v_shape["viseme_weight"] * (0.55 + 0.45 * scale), 0.0, 1.0
            )
            blended["viseme_open"] = _clamp(v_shape["viseme_open"] * scale, 0.0, 1.0)
            blended["viseme_width"] = 1.0 + (v_shape["viseme_width"] - 1.0) * (0.6 + 0.4 * scale)
            blended["viseme_round"] = v_shape["viseme_round"]
            blended["viseme_teeth"] = v_shape["viseme_teeth"]
            blended["viseme_tongue"] = v_shape["viseme_tongue"]
            blended["viseme_lip_tuck"] = v_shape["viseme_lip_tuck"]
            blended["viseme_closed_press"] = v_shape["viseme_closed_press"]
        else:
            blended["viseme_weight"] = 0.0
            blended["viseme_open"] = 0.0
            blended["viseme_width"] = 1.0
            blended["viseme_round"] = 0.0
            blended["viseme_teeth"] = 0.0
            blended["viseme_tongue"] = 0.0
            blended["viseme_lip_tuck"] = 0.0
            blended["viseme_closed_press"] = 0.0

        # Apply manual overrides last
        for k, v in self._param_overrides.items():
            blended[k] = v

        return FaceParams(**blended).clamp()

    # --- Frame stepping & secondary motion ---

    def _blink_closure(self, now: float) -> tuple[float, float]:
        """Compute instantaneous blink closure (0=open, 1=shut) for left & right."""
        if self._blink_start_time is None:
            return 0.0, 0.0
        elapsed = now - self._blink_start_time
        close_dur = 0.055
        hold_dur = 0.025
        open_dur = 0.095
        total = close_dur + hold_dur + open_dur
        if elapsed < 0.0:
            return 0.0, 0.0
        if elapsed < close_dur:
            u = elapsed / close_dur
            closure = u * u
        elif elapsed < close_dur + hold_dur:
            closure = 1.0
        elif elapsed < total:
            u = (elapsed - close_dur - hold_dur) / open_dur
            closure = 1.0 - (1.0 - (1.0 - u) ** 2)
        else:
            self._blink_start_time = None
            if self._blink_double_pending:
                self._blink_double_pending = False
                self._next_blink_time = now + 0.12
            return 0.0, 0.0
        return (
            closure if self._blink_left else 0.0,
            closure if self._blink_right else 0.0,
        )

    def step(self, dt: float) -> FaceParams:
        """Advance spring-damper physics and autonomous micro-behaviors by ``dt``."""
        if not math.isfinite(dt) or dt < 0.0:
            dt = 0.0
        dt = min(dt, 0.25)

        with self._lock:
            # Handle timed emotion expiry
            if self._duration_deadline is not None and time.monotonic() >= self._duration_deadline:
                revert = self._revert_emotion
                self._duration_deadline = None
                self._base_emotion = revert
                self._emotion_weights = {revert: 1.0}
                self._param_overrides.clear()

            self._clock += dt
            now = self._clock

            if self.autonomous_idle:
                if now >= self._next_blink_time and self._blink_start_time is None:
                    self._blink_start_time = now
                    self._blink_left = True
                    self._blink_right = True
                    if not self._blink_double_pending and self._rng.random() < 0.12:
                        self._blink_double_pending = True
                    else:
                        self._blink_double_pending = False
                        self._next_blink_time = now + self._rng.uniform(2.8, 6.0)

                if now >= self._next_saccade_time:
                    self._saccade_x = self._rng.uniform(-0.045, 0.045)
                    self._saccade_y = self._rng.uniform(-0.032, 0.032)
                    self._next_saccade_time = now + self._rng.uniform(0.45, 1.15)
            else:
                self._saccade_x = 0.0
                self._saccade_y = 0.0

            target = self._compute_target()
            scale = self._transition_scale

            # Sub-step for unconditional stability even at large dt spikes.
            max_sub = 0.02
            remaining = dt
            while remaining > 1e-6:
                h = min(remaining, max_sub)
                remaining -= h
                for name in _PARAM_NAMES:
                    lo, hi = PARAM_BOUNDS[name]
                    x = getattr(self.current, name)
                    v = self._velocity[name]
                    t_val = getattr(target, name)
                    omega, zeta = _spring_params(name, scale)
                    accel = (omega * omega) * (t_val - x) - (2.0 * zeta * omega) * v
                    v_next = v + accel * h
                    x_next = x + v_next * h
                    if not (math.isfinite(x_next) and math.isfinite(v_next)):
                        x_next = t_val
                        v_next = 0.0
                    elif x_next < lo:
                        x_next = lo
                        v_next = 0.0
                    elif x_next > hi:
                        x_next = hi
                        v_next = 0.0
                    setattr(self.current, name, x_next)
                    self._velocity[name] = v_next

            return self.get_rendered_params(now)

    def get_rendered_params(self, t: float | None = None) -> FaceParams:
        """Return current spring state layered with blink, breathing, saccades, and tremor."""
        with self._lock:
            now = self._clock if t is None else float(t)
            out = self.current.copy()

            # Blink closure
            bl, br = self._blink_closure(now)
            if bl > 0.0:
                out.left_eye_open *= max(0.0, 1.0 - bl)
                out.left_happy_arc *= max(0.0, 1.0 - bl * 0.65)
            if br > 0.0:
                out.right_eye_open *= max(0.0, 1.0 - br)
                out.right_happy_arc *= max(0.0, 1.0 - br * 0.65)

            if self.autonomous_idle:
                # Subtle organic breathing (0.26 Hz)
                breath = math.sin(now * 2.0 * math.pi * 0.26)
                out.head_bob_y += breath * 0.035
                out.left_brow_y += breath * 0.015
                out.right_brow_y += breath * 0.015
                out.pupil_scale += breath * 0.015
                # Micro-saccades for lifelike presence
                out.gaze_x += self._saccade_x
                out.gaze_y += self._saccade_y

            # Emotion-driven tremor (e.g., afraid / shivering)
            if out.tremor > 0.05:
                tr = out.tremor
                out.head_bob_y += math.sin(now * 41.0) * 0.04 * tr
                out.gaze_x += math.sin(now * 37.0 + 1.1) * 0.03 * tr
                out.pupil_scale += math.sin(now * 29.0) * 0.025 * tr
                out.mouth_open += math.sin(now * 43.0) * 0.02 * tr

            return out.clamp()
