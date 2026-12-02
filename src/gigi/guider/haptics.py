"""
Hand-tap haptics and the separate emergency / alert motor.

Actuators
---------
* ``left`` / ``right`` tappers (mini push-pull solenoids in the grip or wrist
  band) carry *direction* and *stop*.
* ``top`` tapper (optional) carries the "pat" confirmations.
* ``alert`` motor - a separate actuator (vibration motor or a stronger
  solenoid in the palm) used ONLY for the emergency, alert and decision
  phases, so it is never confused with a direction cue.

Tap vocabulary (learn once, same in wheel and bag mode)
-------------------------------------------------------
=================  ===========================================================
Cue                Feel
=================  ===========================================================
TURN_LEFT          one tap on the left
TURN_RIGHT         one tap on the right
STOP               double tap on both sides
UNSURE             slow triple tap on both sides ("I'm unsure, you decide")
ON_TRACK           one soft pat on top (back on the right heading)
WAYPOINT           pat-pat: left-right
ARRIVED            pat-pat-pat-pat: left-right-left-right ("you're there")
ACK                one short tap on both sides (command understood)
ALERT              alert motor: two short buzzes (hazard, pay attention)
DECISION           alert motor: one long buzz, repeated while Gigi waits for you
EMERGENCY          alert motor: rapid buzzing + double tap both sides
=================  ===========================================================

Patterns run on a worker thread. A higher-priority cue interrupts a lower one
(EMERGENCY always wins). Every actuator is forced off after ``max_on_ms``.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

from gigi.guider.config import HapticsConfig
from gigi.guider.gpio import OutputPin

logger = logging.getLogger(__name__)


class Cue(str, Enum):
    TURN_LEFT = "turn_left"
    TURN_RIGHT = "turn_right"
    STOP = "stop"
    UNSURE = "unsure"
    ON_TRACK = "on_track"
    WAYPOINT = "waypoint"
    ARRIVED = "arrived"
    ACK = "ack"
    ALERT = "alert"
    DECISION = "decision"
    EMERGENCY = "emergency"


PRIORITY = {
    Cue.EMERGENCY: 100, Cue.STOP: 80, Cue.DECISION: 70, Cue.ALERT: 65, Cue.UNSURE: 60,
    Cue.TURN_LEFT: 40, Cue.TURN_RIGHT: 40, Cue.ARRIVED: 35, Cue.WAYPOINT: 30,
    Cue.ON_TRACK: 20, Cue.ACK: 10,
}

DESCRIPTIONS = {
    Cue.TURN_LEFT: "One tap on the left means turn left.",
    Cue.TURN_RIGHT: "One tap on the right means turn right.",
    Cue.STOP: "A double tap on both sides means stop.",
    Cue.UNSURE: "A slow triple tap means I'm unsure, you decide.",
    Cue.ON_TRACK: "One soft pat on top means you are back on track.",
    Cue.WAYPOINT: "A left-right pat means we reached a waypoint.",
    Cue.ARRIVED: "Four alternating pats mean you have arrived.",
    Cue.ACK: "A short tap on both sides means I understood you.",
    Cue.ALERT: "Two short buzzes in your palm mean pay attention, hazard nearby.",
    Cue.DECISION: "One long buzz in your palm means I'm waiting for your decision. Say go or press go.",
    Cue.EMERGENCY: "Rapid buzzing means emergency stop.",
}

TRAINING_ORDER = [Cue.TURN_LEFT, Cue.TURN_RIGHT, Cue.STOP, Cue.UNSURE, Cue.ON_TRACK,
                  Cue.WAYPOINT, Cue.ARRIVED, Cue.ALERT, Cue.DECISION, Cue.EMERGENCY]


@dataclass
class Step:
    actuators: tuple[str, ...]
    on_ms: int
    off_ms: int


def build_patterns(cfg: HapticsConfig, has_top: bool) -> dict[Cue, list[Step]]:
    t, g = cfg.tap_ms, cfg.gap_ms
    a = lambda ms: int(ms * cfg.alert_intensity)  # noqa: E731
    pat = ("top",) if has_top else ("left", "right")
    return {
        Cue.TURN_LEFT: [Step(("left",), t, g)],
        Cue.TURN_RIGHT: [Step(("right",), t, g)],
        Cue.STOP: [Step(("left", "right"), t, g), Step(("left", "right"), t, g)],
        Cue.UNSURE: [Step(("left", "right"), t, 450)] * 3,
        Cue.ON_TRACK: [Step(pat, max(t // 2, 20), g)],
        Cue.WAYPOINT: [Step(("left",), t, g), Step(("right",), t, g)],
        Cue.ARRIVED: [Step(("left",), t, 110), Step(("right",), t, 110)] * 2,
        Cue.ACK: [Step(("left", "right"), max(t // 2, 20), g)],
        Cue.ALERT: [Step(("alert",), a(150), 120), Step(("alert",), a(150), 120)],
        Cue.DECISION: [Step(("alert",), a(600), 200)],
        Cue.EMERGENCY: [Step(("alert", "left", "right"), a(100), 60)] * 2
                       + [Step(("alert",), a(100), 60)] * 6,
    }


class HapticController:
    def __init__(self, cfg: HapticsConfig, on_cue: Optional[Callable[[Cue], None]] = None):
        self.cfg = cfg
        mk = lambda name, pin: OutputPin(cfg.driver, pin, cfg.gpio_chip, cfg.active_high, name)  # noqa: E731
        self.pins: dict[str, OutputPin] = {
            "left": mk("left_tapper", cfg.left_tapper),
            "right": mk("right_tapper", cfg.right_tapper),
            "top": mk("top_tapper", cfg.top_tapper),
            "alert": mk("alert_motor", cfg.alert_motor),
        }
        has_top = cfg.top_tapper is not None and cfg.top_tapper >= 0
        self.patterns = build_patterns(cfg, has_top)
        self.on_cue = on_cue
        self.history: list[dict] = []
        self.current: Optional[Cue] = None
        self._q: "queue.PriorityQueue[tuple[int, float, Cue]]" = queue.PriorityQueue()
        self._interrupt = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="guider-haptics", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------
    def play(self, cue: Cue | str) -> None:
        cue = Cue(cue)
        pr = PRIORITY[cue]
        with self._lock:
            if self.current is not None and pr > PRIORITY[self.current]:
                self._interrupt.set()
        self._q.put((-pr, time.time(), cue))
        self.history.append({"t": time.time(), "cue": cue.value})
        del self.history[:-50]
        if self.on_cue:
            try:
                self.on_cue(cue)
            except Exception:
                pass

    def clear(self) -> None:
        """Drop queued cues and stop the one playing (used on user override)."""
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._interrupt.set()

    def state(self) -> dict:
        return {name: p.value for name, p in self.pins.items()}

    def close(self) -> None:
        self._stop.set()
        self.clear()
        self._thread.join(timeout=1)
        for p in self.pins.values():
            p.close()

    # ------------------------------------------------------------------
    def _all_off(self) -> None:
        for p in self.pins.values():
            p.set(False)

    def _sleep(self, ms: int) -> bool:
        """Sleep, returning False if interrupted."""
        return not self._interrupt.wait(ms / 1000.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                _, _, cue = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            with self._lock:
                self.current = cue
                self._interrupt.clear()
            try:
                for step in self.patterns[cue]:
                    on_ms = min(step.on_ms, self.cfg.max_on_ms)
                    for a in step.actuators:
                        self.pins[a].set(True)
                    ok = self._sleep(on_ms)
                    for a in step.actuators:
                        self.pins[a].set(False)
                    if not ok or not self._sleep(step.off_ms):
                        break
            finally:
                self._all_off()
                with self._lock:
                    self.current = None
