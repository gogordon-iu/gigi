"""
Expression and actuation modules for Gigi robot (face display, speech, visemes, movement).
"""

from gigi.expression.face_definitions import CHARACTERS, BASIC_SEQUENCES
from gigi.expression.face_rig import (
    EMOTION_PRESETS,
    EMOTION_ALIASES,
    EMOTION_NAMES,
    VISEME_SHAPES,
    VISEME_NAMES,
    FaceParams,
    FaceAnimator,
    resolve_emotion,
    resolve_viseme,
)
from gigi.expression.face_renderer import ProceduralFaceRenderer, FACE_THEMES
from gigi.expression.face_display import Face
from gigi.expression.speech import Speech
from gigi.expression.visemes import Viseme, text_to_visemes, align_visemes_to_envelope
from gigi.expression.gesture_definitions import BASIC_GESTURES
from gigi.expression.movement import Movement

__all__ = [
    "CHARACTERS",
    "BASIC_SEQUENCES",
    "EMOTION_PRESETS",
    "EMOTION_ALIASES",
    "EMOTION_NAMES",
    "VISEME_SHAPES",
    "VISEME_NAMES",
    "FACE_THEMES",
    "FaceParams",
    "FaceAnimator",
    "ProceduralFaceRenderer",
    "resolve_emotion",
    "resolve_viseme",
    "text_to_visemes",
    "align_visemes_to_envelope",
    "Face",
    "Speech",
    "Viseme",
    "BASIC_GESTURES",
    "Movement",
]
