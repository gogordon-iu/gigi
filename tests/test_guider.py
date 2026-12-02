"""Tests for Guider-We: perception geometry, hazards, decision engine, haptics,
dialogue, navigation and the web dashboard. Runs without any hardware."""

import os
import tempfile
import time
import unittest

import numpy as np

os.environ.setdefault("GIGI_IS_ROBOT", "false")

from gigi.guider.camera import SyntheticCamera  # noqa: E402
from gigi.guider.config import GuiderConfig  # noqa: E402
from gigi.guider.decision import GuidanceEngine, State  # noqa: E402
from gigi.guider.dialogue import parse_intent  # noqa: E402
from gigi.guider.haptics import Cue, HapticController  # noqa: E402
from gigi.guider.navigation import resolve_destination  # noqa: E402
from gigi.guider.types import (Detection, Frame, Hazard, HazardKind, Landmark, PathSectors,  # noqa: E402
                               Perception, Severity)
from gigi.guider.vision.detector import NullDetector, _yolo_postprocess  # noqa: E402
from gigi.guider.vision.geometry import CameraGeometry  # noqa: E402
from gigi.guider.vision.hazards import build_hazards, traffic_light_state  # noqa: E402
from gigi.guider.vision.pipeline import PerceptionPipeline  # noqa: E402


def make_cfg() -> GuiderConfig:
    cfg = GuiderConfig()
    cfg.camera.fps = 1000
    cfg.log_dir = tempfile.mkdtemp()
    cfg.voice.tts = "none"
    return cfg


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def perception(hazards=(), sectors=None, landmarks=()):
    f = Frame(color=np.zeros((480, 640, 3), np.uint8))
    return Perception(frame=f, hazards=list(hazards), sectors=sectors or PathSectors(),
                      landmarks=list(landmarks))


class TestConfig(unittest.TestCase):
    def test_partial_update_keeps_defaults(self):
        cfg = GuiderConfig()
        cfg.update({"mode": "bag", "haptics": {"tap_ms": 60}, "_comment": "x", "bogus": 1})
        self.assertEqual(cfg.mode, "bag")
        self.assertEqual(cfg.haptics.tap_ms, 60)
        self.assertEqual(cfg.haptics.gap_ms, 140)

    def test_shipped_configs_load(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("guider.json", "guider.robot.example.json"):
            cfg = GuiderConfig.load(os.path.join(root, "config", name))
            self.assertIn("classroom", cfg.destinations)


class TestGeometry(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.g = CameraGeometry(self.cfg.camera, 640, 480)

    def test_ground_distance_monotonic(self):
        near, far = self.g.ground_distance(470), self.g.ground_distance(300)
        self.assertLess(near, far)
        self.assertIsNone(self.g.ground_distance(0))  # above the horizon

    def test_flat_floor_is_not_an_obstacle(self):
        sectors, drop = self.g.analyze_depth(self.g.ground_depth_map(), self.cfg.safety)
        self.assertGreater(sectors.center, 5.0)
        self.assertIsNone(drop)

    def test_synthetic_obstacle_and_dropoff(self):
        cam = SyntheticCamera(self.cfg.camera)
        pp = PerceptionPipeline(self.cfg, NullDetector())
        cam.obstacle_enabled, cam.dropoff_enabled = False, True
        p = pp.process(cam.read())
        self.assertTrue(any(h.kind == HazardKind.DROPOFF for h in p.hazards))
        cam.dropoff_enabled = False
        cam.obstacle_enabled = True
        found = False
        for _ in range(60):  # obstacle approaches over time
            cam.t0 -= 0.25
            p = pp.process(cam.read())
            if any(h.kind == HazardKind.OBSTACLE for h in p.hazards):
                found = True
                break
        self.assertTrue(found)

    def test_marker_landmark_found(self):
        cam = SyntheticCamera(self.cfg.camera)
        cam.obstacle_enabled = False
        pp = PerceptionPipeline(self.cfg, NullDetector())
        cam.t0 -= 30  # marker is large/close later in the cycle
        p = pp.process(cam.read())
        self.assertTrue(any(lm.kind == "marker" and lm.ident == "1" for lm in p.landmarks))


class TestHazards(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()

    def hz(self, dets, sectors=None):
        return build_hazards(dets, sectors or PathSectors(), None, self.cfg.safety, self.cfg.vision)

    def test_stop_sign_close_is_decision(self):
        d = Detection("stop_sign", 0.9, (300, 100, 340, 140), distance_m=3.0)
        h = self.hz([d])[0]
        self.assertEqual(h.kind, HazardKind.STOP_SIGN)
        self.assertEqual(h.severity, Severity.DECISION)

    def test_uncertain_crosswalk_asks_user(self):
        d = Detection("crosswalk", 0.45, (100, 300, 500, 470), distance_m=2.0)
        h = self.hz([d])[0]
        self.assertTrue(h.uncertain)
        self.assertIn("not sure", h.message)

    def test_vehicle_in_path_is_emergency(self):
        d = Detection("car", 0.9, (250, 200, 390, 400), distance_m=1.5, bearing_deg=2)
        self.assertEqual(self.hz([d])[0].severity, Severity.EMERGENCY)

    def test_corridor_levels(self):
        s = self.cfg.safety
        for dist, sev in ((0.3, Severity.EMERGENCY), (1.0, Severity.STOP), (2.0, Severity.CAUTION)):
            h = self.hz([], PathSectors(center=dist, left=5, right=1))[0]
            self.assertEqual(h.severity, sev, dist)
        self.assertEqual(self.hz([], PathSectors(center=s.caution_distance_m + 1)), [])

    def test_traffic_light_colour(self):
        img = np.zeros((100, 40, 3), np.uint8)
        img[10:30, 10:30] = (0, 0, 255)  # BGR red, top lamp lit
        self.assertEqual(traffic_light_state(img, (0, 0, 40, 100)), "red")


class TestOnnxDecode(unittest.TestCase):
    def test_postprocess(self):
        cfg = make_cfg()
        nc = 80
        pred = np.zeros((1, 4 + nc, 3), np.float32)
        pred[0, :4, 0] = [320, 240, 100, 200]  # cx, cy, w, h in letterbox space
        pred[0, 4 + 11, 0] = 0.92  # class 11 = "stop sign" in COCO
        pred[0, :4, 1] = [100, 100, 10, 10]
        pred[0, 4 + 0, 1] = 0.1  # below threshold
        from gigi.guider.vision.taxonomy import COCO80

        dets = _yolo_postprocess(pred, 1.0, (0, 80), COCO80, cfg.vision, (480, 640))
        self.assertEqual(len(dets), 1)
        self.assertEqual(dets[0].label, "stop_sign")
        self.assertEqual(dets[0].box, (270, 60, 370, 260))


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.clock = FakeClock()
        self.e = GuidanceEngine(self.cfg, clock=self.clock)

    def run_frames(self, n, **kw):
        out = None
        cues, speech = [], []
        for _ in range(n):
            self.clock.t += 0.1
            out = self.e.step(perception(**kw))
            cues += out.cues
            speech += [s for s, _ in out.speech]
        return out, cues, speech

    def start_route(self, marker="1"):
        route = resolve_destination(f"marker {marker}", {})
        self.e.set_route(route)
        self.assertEqual(self.e.state, State.GUIDING)

    def test_hazard_needs_confirmation_frames(self):
        self.start_route()
        h = Hazard(HazardKind.CROSSING, Severity.DECISION, "Crossing detected.")
        self.run_frames(self.cfg.safety.confirm_frames - 1, hazards=[h])
        self.assertEqual(self.e.state, State.GUIDING)
        _, cues, _ = self.run_frames(1, hazards=[h])
        self.assertEqual(self.e.state, State.DECISION)
        self.assertIn(Cue.DECISION, cues)  # alert motor fires in the decision phase

    def test_decision_waits_for_user_then_suppresses(self):
        self.start_route()
        h = Hazard(HazardKind.STAIRS, Severity.DECISION, "Stairs ahead.")
        self.run_frames(3, hazards=[h])
        self.assertEqual(self.e.state, State.DECISION)
        _, cues, _ = self.run_frames(80, hazards=[h])  # 8 s: re-prompts, still waiting
        self.assertEqual(self.e.state, State.DECISION)
        self.assertGreaterEqual(cues.count(Cue.DECISION), 1)
        self.e.user_go()
        self.run_frames(5, hazards=[h])
        self.assertEqual(self.e.state, State.GUIDING)

    def test_emergency_then_clear_goes_to_decision(self):
        self.start_route()
        h = Hazard(HazardKind.OBSTACLE, Severity.EMERGENCY, "Stop!", 0.3)
        _, cues, speech = self.run_frames(3, hazards=[h])
        self.assertEqual(self.e.state, State.EMERGENCY)
        self.assertIn(Cue.EMERGENCY, cues)
        self.assertFalse(self.e.user_go())  # refused while still blocked
        self.run_frames(self.cfg.safety.clear_frames + 1)
        self.assertEqual(self.e.state, State.DECISION)
        self.assertTrue(self.e.user_go())
        self.assertEqual(self.e.state, State.GUIDING)

    def test_arrival_pat(self):
        self.start_route()
        far = Landmark("marker", "1", 4.0, -20.0)
        _, cues, _ = self.run_frames(3, landmarks=[far])
        self.assertIn(Cue.TURN_LEFT, cues)
        near = Landmark("marker", "1", 0.8, 0.0)
        _, cues, speech = self.run_frames(1, landmarks=[near])
        self.assertEqual(self.e.state, State.ARRIVED)
        self.assertIn(Cue.ARRIVED, cues)
        self.assertTrue(any("arrived" in s for s in speech))

    def test_waypoints(self):
        route = resolve_destination("course", {"course": {"route": [{"marker": 1}, {"marker": 2}]}})
        self.e.set_route(route)
        _, cues, _ = self.run_frames(1, landmarks=[Landmark("marker", "1", 0.5, 0)])
        self.assertIn(Cue.WAYPOINT, cues)
        self.assertEqual(self.e.state, State.GUIDING)
        _, cues, _ = self.run_frames(1, landmarks=[Landmark("marker", "2", 0.5, 0)])
        self.assertIn(Cue.ARRIVED, cues)

    def test_user_stop_always_wins(self):
        self.start_route()
        self.e.user_stop("button")
        out, _, _ = self.run_frames(5)
        self.assertEqual(self.e.state, State.STOPPED)
        self.assertEqual(out.linear, 0.0)

    def test_camera_loss_is_emergency(self):
        self.start_route()
        self.run_frames(2)
        self.clock.t += 5
        self.e.step(None)
        self.assertEqual(self.e.state, State.EMERGENCY)

    def test_stop_obstacle_sidesteps_then_asks(self):
        self.start_route()
        h = Hazard(HazardKind.OBSTACLE, Severity.STOP, "Obstacle ahead.", 1.0)
        out, cues, _ = self.run_frames(4, hazards=[h], sectors=PathSectors(center=1.0, left=4.0, right=0.8))
        self.assertIn(Cue.STOP, cues)
        self.assertIn(Cue.ALERT, cues)  # alert motor on the stop
        self.assertLess(out.angular, 0)  # turning left (the clear side)
        self.run_frames(60, hazards=[h], sectors=PathSectors(center=1.0, left=1.0, right=1.0))
        self.assertEqual(self.e.state, State.DECISION)


class TestHaptics(unittest.TestCase):
    def test_patterns_play_on_sim_pins(self):
        cfg = make_cfg()
        seen = set()
        hc = HapticController(cfg.haptics)
        orig = {n: p.set for n, p in hc.pins.items()}
        for n, p in hc.pins.items():
            p.set = (lambda name, f: (lambda on: (seen.add(name) if on else None, f(on))))(n, orig[n])
        hc.play(Cue.TURN_LEFT)
        hc.play(Cue.EMERGENCY)
        time.sleep(1.5)
        hc.close()
        self.assertIn("alert", seen)
        self.assertFalse(any(p.value for p in hc.pins.values()))


class TestDialogue(unittest.TestCase):
    def test_intents(self):
        cases = {
            "stop": "stop", "Gigi, take me to room 201": "goto", "what's ahead?": "describe",
            "go ahead": "go", "help me I fell": "emergency", "read the sign": "read",
            "teach me the taps": "training", "quiet mode please": "quiet", "where am I": "status",
            "bag mode": "bag", "explore": "explore", "hello gigi": "greet", "cancel the route": "cancel",
        }
        for text, intent in cases.items():
            self.assertEqual(parse_intent(text).name, intent, text)
        self.assertEqual(parse_intent("take me to the elevator").arg, "the elevator")
        self.assertIsNone(parse_intent("purple monkey dishwasher"))


class TestNavigation(unittest.TestCase):
    def test_resolve(self):
        self.assertEqual(resolve_destination("room 201", {}).current.kind, "text")
        self.assertEqual(resolve_destination("the elevator", {}).current.ident, "elevator")
        self.assertEqual(resolve_destination("marker 4", {}).current.ident, "4")
        self.assertEqual(resolve_destination("the exit", {}).current.ident, "exit_sign")
        r = resolve_destination("classroom", {"classroom": {"marker": 2}})
        self.assertEqual((r.current.kind, r.current.ident), ("marker", "2"))
        self.assertIsNone(resolve_destination("narnia", {}))


class TestRuntimeAndWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from gigi.guider.runtime import GuiderRobot
        from gigi.guider.web.app import create_app

        cfg = make_cfg()
        cfg.camera.source = "synthetic"
        cfg.camera.fps = 30
        cfg.destinations = {"classroom": {"marker": 1}}
        cls.robot = GuiderRobot(cfg, detector=NullDetector()).start()
        cls.client = create_app(cls.robot).test_client()
        time.sleep(0.6)

    @classmethod
    def tearDownClass(cls):
        cls.robot.stop()

    def test_dashboard_and_state(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        s = self.client.get("/api/state").get_json()
        self.assertEqual(s["camera"]["source"], "synthetic")
        self.assertIn("engine", s)

    def test_conversation_and_commands(self):
        r = self.client.post("/api/chat", json={"text": "take me to the classroom"}).get_json()
        self.assertTrue(r["ok"])
        time.sleep(0.3)
        self.assertIn(self.robot.engine.state, (State.GUIDING, State.DECISION, State.EMERGENCY))
        self.client.post("/api/command", json={"cmd": "stop"})
        time.sleep(0.2)
        self.assertEqual(self.robot.engine.state, State.STOPPED)
        self.assertEqual(self.robot.drive.left, 0.0)
        r = self.client.post("/api/chat", json={"text": "what's ahead?"}).get_json()
        self.assertTrue(r["reply"])
        self.assertEqual(self.client.post("/api/haptic", json={"cue": "arrived"}).status_code, 200)
        self.assertEqual(self.client.post("/api/haptic", json={"cue": "nope"}).status_code, 400)
        r = self.client.post("/api/study/mark", json={"kind": "false_alarm"}).get_json()
        self.assertEqual(r["summary"]["false_alarms_marked"], 1)
        self.client.post("/api/command", json={"cmd": "button", "arg": "emergency_button"})
        time.sleep(0.2)
        self.assertEqual(self.robot.engine.state, State.EMERGENCY)
        self.assertIsNotNone(self.client.get("/api/state").get_json()["emergency_alert"])


if __name__ == "__main__":
    unittest.main()
