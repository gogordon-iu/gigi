"""
GuiderRobot: wires camera -> perception -> decision -> taps / motors / speech.

Runs a ~10 Hz control loop on a background thread (plan section 5):

    camera frame -> detector + depth corridor -> hazards (debounced)
        -> GuidanceEngine (state machine, confidence check)
        -> wheel command + tap cues + alert motor + one-line speech

The physical stop button is polled every loop and always wins. The web
dashboard and the voice conversation call the same public methods.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional

import cv2

from gigi.guider.camera import SyntheticCamera, ThreadedCamera, create_camera
from gigi.guider.config import GuiderConfig
from gigi.guider.decision import GuidanceEngine, State
from gigi.guider.dialogue import ConversationManager, create_llm
from gigi.guider.drive import create_drive
from gigi.guider.gpio import InputPin
from gigi.guider.haptics import DESCRIPTIONS, TRAINING_ORDER, Cue, HapticController
from gigi.guider.navigation import resolve_destination
from gigi.guider.study_log import StudyLogger
from gigi.guider.types import Perception
from gigi.guider.vision.detector import Detector
from gigi.guider.vision.pipeline import PerceptionPipeline, annotate
from gigi.guider.voice import Listener, Speaker

logger = logging.getLogger(__name__)


class GuiderRobot:
    def __init__(self, cfg: GuiderConfig, detector: Optional[Detector] = None):
        self.cfg = cfg
        self.log = StudyLogger(cfg.log_dir)
        self.engine = GuidanceEngine(cfg)
        self.pipeline = PerceptionPipeline(cfg, detector)
        self.haptics = HapticController(cfg.haptics)
        self.drive = create_drive(cfg.drive, cfg.mode)
        ic = cfg.inputs
        self.buttons = {name: InputPin(ic.driver, getattr(ic, name), ic.gpio_chip, ic.active_low, name)
                        for name in ("stop_button", "go_button", "ask_button", "emergency_button",
                                     "dock_sense")}
        self._btn_prev = {k: False for k in self.buttons}
        self.speaker = Speaker(cfg.voice)
        self.dialogue = ConversationManager(self._actions(), self.say, llm=create_llm(cfg.voice.llm),
                                            scene=self.describe)
        self.listener = Listener(cfg.voice, lambda t: self.chat(t, source="voice"))
        self.listener.is_busy = lambda: self.speaker.busy
        self.camera: Optional[ThreadedCamera] = None
        self.perception: Optional[Perception] = None
        self.emergency_alert: Optional[dict] = None  # shown as a red banner on the dashboard
        self._jpeg: Optional[bytes] = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_ts = 0.0
        self._last_ocr = 0.0
        self._ocr_landmarks: list = []
        self.loop_fps = 0.0
        self.training_active = False

    # ------------------------------------------------------------------ life
    def start(self) -> "GuiderRobot":
        self.camera = ThreadedCamera(create_camera(self.cfg.camera)).start()
        self.log.start_session()
        self.listener.start()
        self._thread = threading.Thread(target=self._loop, name="guider-loop", daemon=True)
        self._thread.start()
        self.say(f"Gigi guide ready. {self.cfg.mode.capitalize()} mode.")
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self.drive.close()
        self.haptics.close()
        self.listener.stop()
        if self.camera:
            self.camera.stop()
        for b in self.buttons.values():
            b.close()
        self.log.close()

    # ------------------------------------------------------------------ loop
    def _loop(self) -> None:
        period = 1.0 / max(self.cfg.loop_hz, 1.0)
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self._tick()
            except Exception:
                logger.exception("Guide loop error")
                self.drive.brake()
            dt = time.time() - t0
            self.loop_fps = 0.9 * self.loop_fps + 0.1 * (1.0 / max(dt, period))
            time.sleep(max(0.0, period - dt))

    def _tick(self) -> None:
        self._poll_buttons()
        frame = self.camera.latest() if self.camera else None
        p: Optional[Perception] = None
        if frame is not None and frame.timestamp != self._last_ts:
            self._last_ts = frame.timestamp
            p = self.pipeline.process(frame)
            self._maybe_ocr(p)
            self.perception = p
        with self._lock:
            out = self.engine.step(p)
            state = self.engine.state
        if state == State.GUIDING:
            self.drive.drive(out.linear, out.angular)
        else:
            self.drive.brake() if (self.drive.left or self.drive.right) else self.drive.drive(0, 0)
        for cue in out.cues:
            self.haptics.play(cue)
        for text, urgent in out.speech:
            self.say(text, urgent)
        for e in out.events:
            self.log.log(e)
            if e.get("type") == "state" and e.get("to") == "EMERGENCY":
                self.emergency_alert = {"t": time.time(), "reason": e.get("reason", "")}
        if p is not None:
            img = annotate(p, state.value, self.engine.direction if state == State.GUIDING else "")
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
            if ok:
                self._jpeg = buf.tobytes()

    def _maybe_ocr(self, p: Perception) -> None:
        dest = self.engine.route.current if self.engine.route else None
        if dest is None or dest.kind != "text" or not self.cfg.vision.enable_ocr:
            return
        if time.time() - self._last_ocr > 2.0:
            self._last_ocr = time.time()
            self._ocr_landmarks = self.pipeline.read_text(p.frame)
            # OCR has no range: use the nearest obstacle straight ahead as a proxy.
            for lm in self._ocr_landmarks:
                c = p.sectors.center
                lm.distance_m = c if c != float("inf") else None
        p.landmarks.extend(self._ocr_landmarks)

    def _poll_buttons(self) -> None:
        for name, pin in self.buttons.items():
            now = pin.pressed()
            rising = now and not self._btn_prev[name]
            if name == "dock_sense" and pin.driver != "sim" and now != self._btn_prev[name]:
                self.set_mode("wheel" if now else "bag")
            self._btn_prev[name] = now
            if not rising:
                continue
            if name == "stop_button":
                self.user_stop("button")
            elif name == "go_button":
                self.user_go("button")
            elif name == "ask_button":
                self.say(self.describe())
            elif name == "emergency_button":
                self.trigger_emergency("Emergency button pressed. Stopping. Alerting your contact.")

    def press_button(self, name: str) -> None:
        """Simulate a physical button press (dashboard / tests)."""
        pin = self.buttons.get(name)
        if pin is None:
            raise KeyError(name)
        pin.sim_value = True
        time.sleep(1.5 / max(self.cfg.loop_hz, 1))
        pin.sim_value = False

    # ------------------------------------------------------------- outputs
    def say(self, text: str, urgent: bool = False) -> None:
        # Quiet mode is enforced in the engine (it only emits safety speech).
        if not text:
            return
        if self.speaker.say(text, urgent):
            self.dialogue.log_robot(text)
            self.log.log({"type": "speech", "text": text, "urgent": urgent})

    # ------------------------------------------------------------ commands
    def user_stop(self, source: str = "web") -> None:
        self.haptics.clear()
        with self._lock:
            self.engine.user_stop(source)
        self.drive.brake()

    def user_go(self, source: str = "web") -> str:
        with self._lock:
            self.engine.user_go(source)
        return ""

    def trigger_emergency(self, message: str = "Emergency. Stopping.") -> None:
        self.drive.brake()
        with self._lock:
            self.engine.emergency(message)
        self.emergency_alert = {"t": time.time(), "reason": message}

    def clear_emergency(self) -> None:
        self.emergency_alert = None

    def goto(self, phrase: str) -> str:
        route = resolve_destination(phrase, self.cfg.destinations)
        if route is None:
            names = ", ".join(self.cfg.destinations) or "a room number, an object like door or elevator, or marker 1"
            return f"Sorry, I don't know {phrase}. Try {names}."
        with self._lock:
            self.engine.set_route(route)
        return ""

    def explore(self) -> None:
        with self._lock:
            self.engine.explore()

    def cancel(self) -> None:
        with self._lock:
            self.engine.cancel()

    def set_detail(self, level: str) -> None:
        self.cfg.detail = "quiet" if level == "quiet" else "detailed"

    def set_mode(self, mode: str) -> str:
        mode = "bag" if mode == "bag" else "wheel"
        if mode != self.cfg.mode:
            self.drive.close()
            self.cfg.mode = mode
            self.drive = create_drive(self.cfg.drive, mode)
            self.log.log({"type": "mode", "mode": mode})
        return "Wheel mode." if mode == "wheel" else "Bag mode."

    def chat(self, text: str, source: str = "web") -> str:
        self.log.log({"type": "chat", "text": text, "source": source})
        return self.dialogue.handle(text, source)

    def describe(self) -> str:
        p = self.perception
        if p is None:
            return "I can't see anything yet."
        parts = [p.describe()] if p.describe() else []
        if p.hazards:
            parts.append(p.hazards[0].message)
        if p.sectors.center != float("inf"):
            parts.append(f"Nearest thing straight ahead is {p.sectors.center:.1f} metres away.")
        return " ".join(parts[:3])

    def read_sign(self) -> str:
        p = self.perception
        if p is None:
            return "I can't see anything yet."
        if not self.pipeline.ocr.available:
            return "Sign reading isn't installed on this robot."
        texts = self.pipeline.read_text(p.frame)
        if not texts:
            return "I can't read any text right now. Try pointing me at the sign."
        words = " ".join(t.ident for t in sorted(texts, key=lambda t: t.bearing_deg))
        return f"The sign says: {words[:120]}."

    def status(self) -> str:
        e = self.engine
        if e.state == State.IDLE:
            return "I'm not guiding right now. Tell me where to go."
        if e.route and e.target and e.target.distance_m:
            return f"Guiding to {e.route.name}. It's about {e.target.distance_m:.0f} metres away."
        if e.route:
            return f"Guiding to {e.route.name}. I can't see it yet."
        return {"GUIDING": "Exploring along the clearest path.",
                "DECISION": f"I'm waiting for you. {e.reason}",
                "STOPPED": "Stopped. Say go to continue.",
                "EMERGENCY": f"Emergency stop. {e.reason}",
                "ARRIVED": "You have arrived."}.get(e.state.value, e.state.value)

    def training(self) -> None:
        """Tap-cue training (plan: 2 minutes of training before the study)."""
        if self.training_active:
            return
        if self.engine.state in (State.GUIDING, State.DECISION):
            self.user_stop("training")  # never train while walking

        def run():
            self.training_active = True
            try:
                self.say("Tap training. I'll describe each pattern, then play it.")
                time.sleep(3.5)
                for cue in TRAINING_ORDER:
                    if self._stop.is_set() or not self.training_active:
                        break
                    text = DESCRIPTIONS[cue]
                    self.speaker.say(text, dedupe=False)
                    self.dialogue.log_robot(text, "training")
                    time.sleep(0.07 * len(text) + 0.5)
                    self.haptics.play(cue)
                    time.sleep(2.5)
                self.say("Training done.")
            finally:
                self.training_active = False

        threading.Thread(target=run, name="guider-training", daemon=True).start()

    def _actions(self) -> dict:
        return {
            "goto": self.goto, "explore": self.explore, "stop": lambda: self.user_stop("voice"),
            "go": lambda: self.user_go("voice"), "cancel": self.cancel,
            "emergency": self.trigger_emergency, "describe": self.describe, "read": self.read_sign,
            "status": self.status, "set_detail": self.set_detail, "set_mode": self.set_mode,
            "training": self.training,
        }

    # ------------------------------------------------------------- web data
    def jpeg(self) -> Optional[bytes]:
        return self._jpeg

    def set_sim(self, obstacle: Optional[bool] = None, dropoff: Optional[bool] = None) -> bool:
        src = self.camera.source if self.camera else None
        if not isinstance(src, SyntheticCamera):
            return False
        if obstacle is not None:
            src.obstacle_enabled = obstacle
        if dropoff is not None:
            src.dropoff_enabled = dropoff
        return True

    def snapshot(self) -> dict:
        p = self.perception
        src = self.camera.source if self.camera else None
        return {
            "engine": self.engine.snapshot(),
            "mode": self.cfg.mode,
            "detail": self.cfg.detail,
            "camera": {"source": src.name if src else None, "depth": bool(src and src.has_depth),
                       "sim": isinstance(src, SyntheticCamera),
                       "sim_obstacle": getattr(src, "obstacle_enabled", None),
                       "sim_dropoff": getattr(src, "dropoff_enabled", None)},
            "model": self.pipeline.detector.name,
            "loop_fps": round(self.loop_fps, 1),
            "perception": None if p is None else {
                "detections": [d.to_dict() for d in p.detections],
                "hazards": [h.to_dict() for h in p.hazards],
                "sectors": p.sectors.to_dict(),
                "landmarks": [lm.to_dict() for lm in p.landmarks if lm.kind != "object"],
                "latency_ms": round(p.latency_ms, 1),
            },
            "haptics": {"pins": self.haptics.state(), "current": self.haptics.current.value
                        if self.haptics.current else None, "history": self.haptics.history[-12:]},
            "drive": self.drive.state(),
            "conversation": [t.to_dict() for t in self.dialogue.history[-40:]],
            "study": self.log.summary(),
            "emergency_alert": self.emergency_alert,
            "training": self.training_active,
            "destinations": list(self.cfg.destinations),
            "tts": self.speaker.backend,
        }
