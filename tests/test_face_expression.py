"""Comprehensive tests for Gigi's procedural expressive face subsystem.

Covers:
- All 18 emotion presets, aliases, intensity scaling, multi-emotion blending,
  and Russell circumplex valence/arousal mapping.
- All 10 phonetic visemes, rule-based English/Spanish ``text_to_visemes()``,
  ``align_visemes_to_envelope()``, and legacy ``Viseme.set_viseme()`` output.
- Second-order spring-damper convergence and numerical stability.
- Renderer output shape/dtype, visual distinctiveness across emotions and
  visemes, and CPU frame-time performance (< 20 ms/frame at 800x480).
- Full ``Face(headless=True)`` backward compatibility with legacy calls and
  overlays.
"""

from __future__ import annotations

import math
import sys
import time
import unittest
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = str(PROJECT_ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from gigi.expression.face_definitions import BASIC_SEQUENCES, CHARACTERS, GLOBAL_PARTS
from gigi.expression.face_display import Face
from gigi.expression.face_renderer import ProceduralFaceRenderer
from gigi.expression.face_rig import (
    EMOTION_ALIASES,
    EMOTION_NAMES,
    EMOTION_PRESETS,
    PARAM_BOUNDS,
    VISEME_NAMES,
    VISEME_SHAPES,
    FaceAnimator,
    FaceParams,
    resolve_emotion,
    resolve_viseme,
)
from gigi.expression.visemes import (
    Viseme,
    align_visemes_to_envelope,
    text_to_visemes,
)


class TestFaceRigAndEmotions(unittest.TestCase):
    """Tests for FaceParams, presets, aliases, blending, and spring physics."""

    def test_required_emotions_present(self):
        required = {
            "neutral",
            "happy",
            "excited",
            "sad",
            "curious",
            "surprised",
            "smug",
            "shy",
            "afraid",
            "angry",
            "confused",
            "thinking",
            "sleepy",
            "proud",
            "love",
            "disgusted",
            "playful",
            "listening",
        }
        self.assertTrue(required.issubset(set(EMOTION_NAMES)))
        self.assertEqual(len(EMOTION_PRESETS), 18)

    def test_emotion_presets_within_bounds_and_finite(self):
        for emo, values in EMOTION_PRESETS.items():
            for param, (lo, hi) in PARAM_BOUNDS.items():
                self.assertIn(param, values, f"Missing {param} in preset {emo}")
                val = values[param]
                self.assertTrue(math.isfinite(val), f"Non-finite {param} in {emo}")
                self.assertGreaterEqual(val, lo - 1e-6, f"{emo}.{param} below {lo}")
                self.assertLessEqual(val, hi + 1e-6, f"{emo}.{param} above {hi}")

    def test_emotion_aliases_resolve(self):
        for alias, target in EMOTION_ALIASES.items():
            self.assertEqual(resolve_emotion(alias), target)
            self.assertIn(target, EMOTION_PRESETS)
        self.assertEqual(resolve_emotion("SMILE"), "happy")
        self.assertEqual(resolve_emotion("scared"), "afraid")
        with self.assertRaises(KeyError):
            resolve_emotion("nonexistent_mood_xyz")

    def test_intensity_scaling_and_blending(self):
        anim = FaceAnimator(autonomous_idle=False)
        anim.set_emotion("happy", intensity=0.5)
        half_happy = anim.snap_to_target()
        anim.set_emotion("happy", intensity=1.0)
        full_happy = anim.snap_to_target()
        anim.set_emotion("neutral")
        neutral = anim.snap_to_target()
        self.assertGreater(half_happy.mouth_smile, neutral.mouth_smile)
        self.assertLess(half_happy.mouth_smile, full_happy.mouth_smile)

        anim.blend_emotions({"shy": 0.6, "happy": 0.4})
        blended = anim.snap_to_target()
        self.assertGreater(blended.blush, 0.5)
        self.assertGreater(blended.mouth_smile, 0.35)

    def test_intensity_above_one_exaggerates(self):
        anim = FaceAnimator(autonomous_idle=False)
        anim.set_emotion("curious", intensity=1.0)
        normal = anim.snap_to_target()
        anim.set_emotion("curious", intensity=1.4)
        exaggerated = anim.snap_to_target()
        self.assertGreater(exaggerated.left_brow_y, normal.left_brow_y)
        self.assertGreater(exaggerated.head_tilt, normal.head_tilt)
        self.assertLessEqual(exaggerated.head_tilt, 1.0)

    def test_valence_arousal_mapping(self):
        anim = FaceAnimator(autonomous_idle=False)
        anim.set_valence_arousal(0.9, 0.9)
        pos_high = anim.snap_to_target()
        anim.set_valence_arousal(-0.9, -0.7)
        neg_low = anim.snap_to_target()
        self.assertGreater(pos_high.mouth_smile, 0.5)
        self.assertLess(neg_low.mouth_smile, -0.2)

    def test_spring_damper_convergence_and_stability(self):
        anim = FaceAnimator(initial_emotion="neutral", autonomous_idle=False)
        anim.set_emotion("surprised")
        # Step with a mix of small and unusually large dt spikes
        for dt in (0.016, 0.033, 0.25, 0.05, 0.016):
            p = anim.step(dt)
            for k, v in p.as_dict().items():
                self.assertTrue(math.isfinite(v), f"Non-finite {k} after dt={dt}")

        for _ in range(90):
            p = anim.step(1.0 / 60.0)
        target = EMOTION_PRESETS["surprised"]
        self.assertAlmostEqual(p.left_brow_y, target["left_brow_y"], delta=0.05)
        self.assertAlmostEqual(p.mouth_open, target["mouth_open"], delta=0.05)

    def test_blink_closes_and_reopens(self):
        anim = FaceAnimator(initial_emotion="neutral", autonomous_idle=False)
        anim.trigger_blink(left=True, right=True)
        mid = anim.step(0.065)
        self.assertLess(mid.left_eye_open, 0.2)
        self.assertLess(mid.right_eye_open, 0.2)
        for _ in range(15):
            end = anim.step(0.02)
        self.assertGreater(end.left_eye_open, 0.9)
        self.assertGreater(end.right_eye_open, 0.9)


class TestVisemes(unittest.TestCase):
    """Tests for phonetic viseme mapping and legacy backward compatibility."""

    def test_viseme_catalog_complete(self):
        expected = {"SIL", "MBP", "FV", "TH", "SZ", "EE", "IH", "AA", "OH", "OO"}
        self.assertEqual(set(VISEME_NAMES), expected)
        for name in expected:
            self.assertIn(name, VISEME_SHAPES)

    def test_resolve_viseme_tokens_and_legacy_ids(self):
        self.assertEqual(resolve_viseme("AA:0.85"), ("AA", 0.85))
        self.assertEqual(resolve_viseme("oh"), ("OH", 1.0))
        self.assertEqual(resolve_viseme("1"), ("SIL", 0.0))
        self.assertEqual(resolve_viseme("4")[0], "AA")
        self.assertEqual(resolve_viseme("UNKNOWN_XYZ"), ("SIL", 0.0))

    def test_text_to_visemes_english_and_spanish(self):
        seq = text_to_visemes("Hello, my friend! Think about it.")
        self.assertGreater(len(seq), 5)
        self.assertTrue(all(v in VISEME_SHAPES for v in seq))
        self.assertIn("TH", seq)
        self.assertIn("MBP", seq)
        self.assertIn("FV", seq)
        self.assertIn("SIL", seq)

        es_seq = text_to_visemes("¡Hola! Muestra tu figura.")
        self.assertGreater(len(es_seq), 4)
        self.assertTrue(all(v in VISEME_SHAPES for v in es_seq))

    def test_align_visemes_to_envelope(self):
        env = [0.0, 0.02, 0.5, 0.9, 0.6, 0.01, 0.8, 0.0]
        tokens = align_visemes_to_envelope(["MBP", "AA", "OH"], env)
        self.assertEqual(len(tokens), len(env))
        self.assertTrue(tokens[0].startswith("SIL:"))
        self.assertTrue(tokens[1].startswith("SIL:"))
        self.assertTrue(tokens[5].startswith("SIL:"))
        self.assertTrue(tokens[-1].startswith("SIL:"))
        self.assertFalse(tokens[3].startswith("SIL:"))

    def test_align_visemes_all_sil_stays_silent(self):
        tokens = align_visemes_to_envelope(["SIL", "SIL"], [0.0, 0.8, 0.9, 0.0])
        self.assertEqual(tokens, ["SIL:0.00", "SIL:0.00", "SIL:0.00", "SIL:0.00"])

    def test_viseme_legacy_and_procedural_modes(self):
        face = Face(headless=True, render_mode="procedural")

        class _DummySpeech:
            sample_rate = 0.1
            audio_objects = {}

        vis = Viseme(face=face, speech=_DummySpeech())
        # Legacy call without text preserves "1".."4" output
        legacy = vis.set_viseme([0.0, 0.5, 1.0])
        self.assertEqual(legacy, {"Mouth": ("talk", ["1", "3", "4"])})

        # Procedural call with text emits phonetic "<VISEME>:<openness>" tokens
        phonetic = vis.set_viseme([0.0, 0.8, 0.9, 0.5, 0.0], text="Hello Gigi!")
        self.assertEqual(phonetic["Mouth"][0], "talk")
        self.assertEqual(len(phonetic["Mouth"][1]), 5)
        self.assertTrue(phonetic["Mouth"][1][0].startswith("SIL:"))
        self.assertTrue(":" in phonetic["Mouth"][1][1])


class TestProceduralRenderer(unittest.TestCase):
    """Tests for output validity, visual distinctiveness, and Orange Pi speed."""

    def test_render_output_and_distinct_emotions(self):
        renderer = ProceduralFaceRenderer(width=400, height=240, theme="gigi")
        anim = FaceAnimator(autonomous_idle=False)
        frames = {}
        for emo in EMOTION_NAMES:
            anim.clear_viseme()
            anim.set_emotion(emo)
            frame = renderer.render(anim.snap_to_target(), t=0.4)
            self.assertEqual(frame.shape, (240, 400, 3))
            self.assertEqual(frame.dtype, np.uint8)
            frames[emo] = frame

        pairs = [
            ("happy", "sad"),
            ("curious", "smug"),
            ("surprised", "sleepy"),
            ("shy", "afraid"),
            ("angry", "proud"),
            ("neutral", "excited"),
        ]
        for a, b in pairs:
            diff = float(np.mean(np.abs(frames[a].astype(np.float32) - frames[b].astype(np.float32))))
            self.assertGreater(diff, 2.0, f"Emotions {a!r} and {b!r} look too similar (diff={diff:.2f})")

    def test_render_distinct_visemes(self):
        renderer = ProceduralFaceRenderer(width=400, height=240, theme="gigi")
        anim = FaceAnimator(initial_emotion="neutral", autonomous_idle=False)
        frames = {}
        for v in ("SIL", "MBP", "AA", "OH", "OO", "EE", "FV"):
            if v == "SIL":
                anim.clear_viseme()
            else:
                anim.set_viseme(v, openness=0.95)
            frames[v] = renderer.render(anim.snap_to_target(), t=0.3)

        for a, b in (("SIL", "AA"), ("AA", "OO"), ("OH", "EE"), ("MBP", "AA"), ("AA", "FV")):
            diff = float(np.mean(np.abs(frames[a].astype(np.float32) - frames[b].astype(np.float32))))
            self.assertGreater(diff, 0.35, f"Visemes {a} and {b} differ too little (diff={diff:.2f})")

    def test_render_performance_800x480(self):
        renderer = ProceduralFaceRenderer(width=800, height=480, theme="gigi")
        anim = FaceAnimator(autonomous_idle=True)
        # Warm-up
        renderer.render(anim.step(1.0 / 30.0), t=0.0)
        t0 = time.perf_counter()
        n = 60
        for i in range(n):
            renderer.render(anim.step(1.0 / 30.0), t=i / 30.0)
        mean_ms = ((time.perf_counter() - t0) * 1000.0) / n
        self.assertLess(mean_ms, 20.0, f"800x480 render too slow: {mean_ms:.2f} ms/frame")


class TestFaceHeadlessCompatibility(unittest.TestCase):
    """Tests that Face(headless=True) stays 100% compatible with legacy callers."""

    def test_basic_sequences_include_emotions(self):
        self.assertIn("fuzzy", CHARACTERS)
        for legacy_key in ("idle", "smile", "blink", "talk", "look_left", "look_right", "look_up", "look_down"):
            self.assertIn(legacy_key, BASIC_SEQUENCES)
        for emo in EMOTION_NAMES:
            self.assertIn(emo, BASIC_SEQUENCES)

    def test_headless_face_api_and_overlays(self):
        face = Face(character="fuzzy", full_screen=False, render_mode="procedural", headless=True)
        try:
            self.assertEqual(face.render_mode, "procedural")
            self.assertIn("curious", face.list_emotions())
            self.assertIn("AA", face.list_visemes())

            # Programmatic API
            self.assertEqual(face.set_emotion("smug"), "smug")
            self.assertEqual(face.get_face_state()["emotion"], "smug")
            face.blend_emotions({"happy": 0.6, "shy": 0.4})
            face.set_valence_arousal(0.5, 0.5)
            face.set_gaze(0.4, -0.2)
            face.set_viseme("OH", 0.9)
            face.trigger_blink()

            # Legacy set_face returns a fresh writable BGR ndarray
            img1 = face.set_face({part: ("idle", "1") for part in GLOBAL_PARTS})
            img2 = face.set_face({part: ("idle", "1") for part in GLOBAL_PARTS})
            self.assertIsInstance(img1, np.ndarray)
            self.assertEqual(img1.shape[2], 3)
            self.assertTrue(img1.flags.writeable)
            self.assertIsNot(img1, img2)

            # Sequences & aliases
            combined, delay = face.combine_sequences([(0.1, BASIC_SEQUENCES["talk"]), (0.5, BASIC_SEQUENCES["look_left"])])
            self.assertGreater(delay, 0.0)
            combined_alias, _ = face.combine_seuqences([(0.1, BASIC_SEQUENCES["talk"])])
            self.assertIn("Mouth", combined_alias)
            self.assertIn("Mouth", combined)

            face.run_sequence("blink")
            face.run_sequence("curious")
            face.generate_face(BASIC_SEQUENCES["look_left"], delay=0.1)

            # Overlays & text
            face.feedback_state = "listening"
            face.overlay_text = "Hello Gigi"
            face.update_reading_fluency(active=True, passage_words=["Hello", "world"], current_word_idx=0)
            face.display_text("Test message")
            face.display_text(None)
            self.assertTrue(face.show_face)

            # Regression: generate_face stop_condition notifies stop_event in procedural mode
            import threading
            ev = threading.Event()
            face.generate_face(
                BASIC_SEQUENCES["blink"],
                stop_event=ev,
                stop_condition={"face"},
                delay=0.05,
            )
            self.assertTrue(ev.is_set(), "stop_condition={'face'} must set stop_event in procedural mode")

            # Regression: _generate_face_procedural rejects non-positive delay and max_frames
            with self.assertRaises(ValueError):
                face._generate_face_procedural(BASIC_SEQUENCES["blink"], delay=0.0)
            with self.assertRaises(ValueError):
                face._generate_face_procedural(BASIC_SEQUENCES["blink"], delay=0.05, max_frames=0)

            # Regression: legacy 1-part basic_sequences["idle"] resets emotion back to neutral
            face.set_emotion("smug")
            self.assertEqual(face.get_face_state()["emotion"], "smug")
            face.run_sequence("idle")
            self.assertEqual(face.get_face_state()["emotion"], "neutral")

            # Regression: set_face keeps autonomous blinking alive (not frozen)
            face.set_emotion("happy")
            face.animator.autonomous_idle = True
            face.trigger_blink(True, True)
            face.animator.step(0.065)  # mid-blink closure
            import time as _time
            face._last_anim_time = _time.monotonic()
            blink_frame = face.set_face({"Eyes": ("idle", "1")})
            self.assertIsInstance(blink_frame, np.ndarray)
            self.assertLess(face.animator.get_rendered_params().left_eye_open, 0.35)

            # Regression: robot.run_character standalone emotion uses animate=True
            from gigi.core.robot import Character
            called = []

            class _SpyFace:
                IMAGE_OPTION = "cv"
                render_mode = "procedural"
                show_face = True

                def display_image_file(self, filename=None):
                    pass

                def set_emotion(self, emotion, intensity=1.0, animate=False):
                    called.append((emotion, intensity, animate))

            dummy = object.__new__(Character)
            dummy.face = _SpyFace()
            dummy.speech = None
            dummy.viseme = None
            dummy.movement = None
            dummy.egocentric_db = {}
            dummy.run_character(face_data={"emotion": "surprised"})
            self.assertEqual(called, [("surprised", 1.0, True)])
        finally:
            face.stop_face()


if __name__ == "__main__":
    unittest.main(verbosity=2)
