"""
Guidance and decision engine (the "brain" of Guider-We).

Runs once per camera frame (~10 Hz). Input: a :class:`Perception` and the
user's commands. Output: a wheel command, haptic cues and short speech.

States
------
IDLE       not guiding; waits for a command ("take me to room 201").
GUIDING    leading the user along the clearest path / towards the goal.
DECISION   stopped at a crossing, stairs, curb, blocked path or an uncertain
           detection. Gigi says what it sees, buzzes the alert motor every few
           seconds and waits. Only the USER can continue ("go" / go button).
           Gigi never tells the user to cross.
STOPPED    the user pressed stop / said stop. User control always wins.
EMERGENCY  imminent collision, lost camera, or the user asked for help.
           Motors brake, alert motor buzzes rapidly. When the danger clears
           Gigi moves to DECISION and waits for the user.
ARRIVED    the destination was reached - "arrived" pat on the hand.

The engine is pure logic (no hardware), so it is unit-tested directly.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from gigi.guider.config import GuiderConfig
from gigi.guider.haptics import Cue
from gigi.guider.navigation import Route
from gigi.guider.types import Hazard, HazardKind, Landmark, Perception, Severity


class State(str, Enum):
    IDLE = "IDLE"
    GUIDING = "GUIDING"
    DECISION = "DECISION"
    STOPPED = "STOPPED"
    EMERGENCY = "EMERGENCY"
    ARRIVED = "ARRIVED"


@dataclass
class Output:
    linear: float = 0.0
    angular: float = 0.0
    cues: list[Cue] = field(default_factory=list)
    speech: list[tuple[str, bool]] = field(default_factory=list)  # (text, urgent)
    events: list[dict] = field(default_factory=list)

    def merge(self, other: "Output") -> None:
        self.cues += other.cues
        self.speech += other.speech
        self.events += other.events


class GuidanceEngine:
    def __init__(self, cfg: GuiderConfig, clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.clock = clock
        self.state = State.IDLE
        self.reason = ""
        self.route: Optional[Route] = None
        self.exploring = False
        self.decision_hazard: Optional[Hazard] = None
        self.emergency_from_perception = False
        self.target: Optional[Landmark] = None
        self.direction = "center"
        self.top_hazard: Optional[Hazard] = None
        self._pending = Output()
        self._seen: dict[str, int] = {}
        self._missing: dict[str, int] = {}
        self._latest: dict[str, Hazard] = {}
        self._suppressed: dict[HazardKind, float] = {}
        self._said: dict[str, float] = {}
        self._last_frame = clock()
        self._last_prompt = 0.0
        self._last_turn_cue = 0.0
        self._blocked_since: Optional[float] = None
        self._state_since = clock()
        self._last_target_seen = clock()
        self._last_search_msg = 0.0
        self._clear_count = 0

    # ------------------------------------------------------------------ helpers
    def _set_state(self, s: State, reason: str = "") -> None:
        if s != self.state or reason != self.reason:
            self._pending.events.append({"type": "state", "from": self.state.value, "to": s.value,
                                         "reason": reason})
        self.state, self.reason = s, reason
        self._state_since = self.clock()

    def _cue(self, *cues: Cue) -> None:
        self._pending.cues.extend(cues)
        for c in cues:
            self._pending.events.append({"type": "cue", "cue": c.value})

    def _say(self, text: str, urgent: bool = False, key: Optional[str] = None, every: float = 0.0) -> None:
        k = key or text
        now = self.clock()
        if every and now - self._said.get(k, -1e9) < every:
            return
        self._said[k] = now
        self._pending.speech.append((text, urgent))

    @property
    def active(self) -> bool:
        return self.route is not None or self.exploring

    # ------------------------------------------------------------- user inputs
    def set_route(self, route: Optional[Route]) -> None:
        self.route = route
        self.exploring = False
        self.target = None
        self._last_target_seen = self.clock()
        if route is None:
            self._set_state(State.IDLE, "route cancelled")
            return
        self._pending.events.append({"type": "route", "route": route.to_dict()})
        self._cue(Cue.ACK)
        self._say(f"Okay, guiding you to {route.name}.")
        self._set_state(State.GUIDING, f"to {route.name}")

    def explore(self) -> None:
        self.route = None
        self.exploring = True
        self._cue(Cue.ACK)
        self._say("Okay, I'll lead you along the clearest path.")
        self._set_state(State.GUIDING, "explore")

    def cancel(self) -> None:
        self.route = None
        self.exploring = False
        self._cue(Cue.ACK)
        self._say("Guidance cancelled.")
        self._set_state(State.IDLE, "cancelled")

    def user_stop(self, source: str = "user") -> None:
        self._pending.events.append({"type": "user", "cmd": "stop", "source": source})
        self._cue(Cue.STOP)
        if self.state != State.STOPPED:
            self._say("Stopped. Say go when you're ready.", urgent=True)
        self._set_state(State.STOPPED, f"stopped by {source}")

    def user_go(self, source: str = "user") -> bool:
        """Continue after a stop / decision. Returns False if refused."""
        self._pending.events.append({"type": "user", "cmd": "go", "source": source})
        if self.state == State.EMERGENCY and self._emergency_present():
            self._say("I still see something right in front of you. Please check with your cane.", urgent=True)
            self._cue(Cue.UNSURE)
            return False
        if self.state == State.DECISION and self.decision_hazard is not None:
            # The user made the call; don't re-stop for the same thing right away.
            self._suppressed[self.decision_hazard.kind] = self.clock() + 10.0
        self.decision_hazard = None
        if not self.active:
            self._cue(Cue.ACK)
            self._say("Okay. Tell me where to go, or say explore.")
            self._set_state(State.IDLE, "")
            return True
        self._cue(Cue.ACK)
        self._say("Okay, going.")
        self._blocked_since = None
        self._set_state(State.GUIDING, "user go")
        return True

    def emergency(self, message: str, from_perception: bool = False) -> None:
        if self.state != State.EMERGENCY:
            self._cue(Cue.EMERGENCY)
            self._say(message, urgent=True)
        self.emergency_from_perception = from_perception
        self._clear_count = 0
        self._set_state(State.EMERGENCY, message)

    # ---------------------------------------------------------- perception loop
    def _debounce(self, hazards: list[Hazard]) -> list[Hazard]:
        need = max(self.cfg.safety.confirm_frames, 1)
        keys = set()
        for h in hazards:
            k = h.key
            keys.add(k)
            self._seen[k] = self._seen.get(k, 0) + 1
            self._missing[k] = 0
            self._latest[k] = h
        for k in list(self._seen):
            if k not in keys:
                self._missing[k] = self._missing.get(k, 0) + 1
                if self._missing[k] >= self.cfg.safety.clear_frames:
                    self._seen.pop(k, None)
                    self._latest.pop(k, None)
        confirmed = []
        now = self.clock()
        for k, n in self._seen.items():
            h = self._latest[k]
            req = max(need - 1, 1) if h.severity == Severity.EMERGENCY else need
            if n < req or self._missing.get(k, 0) > 0:
                continue
            if h.severity <= Severity.DECISION and self._suppressed.get(h.kind, 0) > now:
                continue
            if n == req:
                self._pending.events.append({"type": "hazard", **h.to_dict()})
            confirmed.append(h)
        confirmed.sort(key=lambda x: (-int(x.severity), x.distance_m if x.distance_m is not None else 99))
        return confirmed

    def _emergency_present(self) -> bool:
        return any(h.severity == Severity.EMERGENCY and self._missing.get(k, 0) == 0
                   for k, h in self._latest.items())

    def _find_target(self, p: Perception) -> Optional[Landmark]:
        dest = self.route.current if self.route else None
        if dest is None:
            return None
        matches = [lm for lm in p.landmarks if dest.matches(lm)]
        if not matches:
            return None
        return min(matches, key=lambda lm: lm.distance_m if lm.distance_m is not None else 99)

    def step(self, p: Optional[Perception]) -> Output:
        now = self.clock()
        out, self._pending = self._pending, Output()
        if p is None:
            if self.active and self.state in (State.GUIDING, State.DECISION) and \
                    now - self._last_frame > self.cfg.safety.camera_timeout_s:
                self.emergency("I've lost the camera. Stopping. Please use your cane.")
            out.merge(self._pending)
            self._pending = Output()
            return out
        self._last_frame = now
        confirmed = self._debounce(p.hazards)
        top = confirmed[0] if confirmed else None
        self.top_hazard = top
        self.target = self._find_target(p) if self.route else None
        if self.target is not None:
            self._last_target_seen = now

        if self.state == State.EMERGENCY:
            if not self._emergency_present():
                self._clear_count += 1
            else:
                self._clear_count = 0
            if self.emergency_from_perception and self._clear_count >= self.cfg.safety.clear_frames:
                self._enter_decision(None, "The path is clear now. Say go when you're ready.")
        elif self.state == State.DECISION:
            if top and top.severity == Severity.EMERGENCY:
                self.emergency(top.message, from_perception=True)
            elif now - self._last_prompt > self.cfg.safety.decision_reprompt_s:
                self._last_prompt = now
                self._cue(Cue.DECISION)
        elif self.state == State.ARRIVED:
            if now - self._state_since > 3.0:
                self._set_state(State.IDLE, "")
        elif self.state == State.GUIDING:
            self._guide(p, top, confirmed, out)
        elif self.state == State.IDLE:
            # Passive safety: even when not guiding, warn about vehicles about to hit.
            if top and top.severity == Severity.EMERGENCY and top.kind == HazardKind.VEHICLE:
                self._cue(Cue.ALERT)
                self._say(top.message, urgent=True, key="idle-" + top.key, every=5)

        out.merge(self._pending)
        self._pending = Output()
        return out

    # ------------------------------------------------------------------ states
    def _enter_decision(self, hazard: Optional[Hazard], message: str) -> None:
        self.decision_hazard = hazard
        cues = [Cue.STOP]
        if hazard is not None and hazard.uncertain:
            cues.append(Cue.UNSURE)
        cues.append(Cue.DECISION)
        self._cue(*cues)
        self._say(message, urgent=True)
        self._last_prompt = self.clock()
        self._set_state(State.DECISION, message)

    def _guide(self, p: Perception, top: Optional[Hazard], confirmed: list[Hazard], out: Output) -> None:
        now = self.clock()
        s = self.cfg.safety
        detailed = self.cfg.detail == "detailed"

        if top is not None and top.severity == Severity.EMERGENCY:
            self.emergency(top.message, from_perception=True)
            return
        if top is not None and top.severity == Severity.DECISION:
            self._enter_decision(top, top.message)
            return

        # --- arrival ---------------------------------------------------------
        dest = self.route.current if self.route else None
        if dest is not None and self.target is not None:
            t = self.target
            close = t.distance_m is not None and t.distance_m <= dest.arrive_m
            if close and abs(t.bearing_deg) < 30:
                if self.route.is_last:
                    self._cue(Cue.ARRIVED)
                    self._say(f"You have arrived at {self.route.name}.", urgent=True)
                    self._pending.events.append({"type": "arrived", "route": self.route.name})
                    self.route = None
                    self._set_state(State.ARRIVED, dest.name)
                    return
                nxt = self.route.advance()
                self._cue(Cue.WAYPOINT)
                self._say(f"Waypoint reached. Next, {nxt.name}.")
                self._pending.events.append({"type": "waypoint", "name": dest.name})
                self.target = None
        elif dest is not None and now - self._last_target_seen > 15 and now - self._last_search_msg > 15:
            self._last_search_msg = now
            self._say(f"I can't see {dest.name} yet. Still looking.")

        # --- obstacle in the way: stop / sidestep ------------------------------
        sec = p.sectors
        if top is not None and top.severity == Severity.STOP:
            if self._blocked_since is None:
                self._blocked_since = now
                self._cue(Cue.STOP, Cue.ALERT)
                self._say(top.message, urgent=True, key=top.key, every=4)
            side = None
            if max(sec.left, sec.right) > s.stop_distance_m:
                side = "left" if sec.left >= sec.right else "right"
            if side and side != self.direction:
                self.direction = side
                self._last_turn_cue = now
                self._cue(Cue.TURN_LEFT if side == "left" else Cue.TURN_RIGHT)
            out.linear, out.angular = 0.0, (-0.5 if side == "left" else 0.5) if side else 0.0
            if now - self._blocked_since > 5.0:
                self._blocked_since = None
                self._enter_decision(None, "The path is blocked. You decide.")
                self._cue(Cue.UNSURE)
            return
        self._blocked_since = None

        # --- steering ----------------------------------------------------------
        desired = self.target.bearing_deg if self.target is not None else 0.0
        if sec.center < s.caution_distance_m:
            best = sec.best_heading()
            if best != "center":
                desired = -25.0 if best == "left" else 25.0
        if top is not None and top.severity == Severity.CAUTION:
            # A vehicle nearby buzzes the alert motor (at most every 8 s).
            if top.kind == HazardKind.VEHICLE and now - self._said.get("alert-" + top.key, -1e9) > 8:
                self._said["alert-" + top.key] = now
                self._cue(Cue.ALERT)
            if detailed or top.kind == HazardKind.VEHICLE:
                self._say(top.message, key=f"caution-{top.kind.value}", every=8)
        for h in confirmed:
            if h.severity == Severity.INFO and detailed:
                self._say(h.message, key=h.key, every=15)

        direction = "left" if desired < -12 else "right" if desired > 12 else "center"
        if direction != self.direction and now - self._last_turn_cue > 1.5:
            if direction == "left":
                self._cue(Cue.TURN_LEFT)
            elif direction == "right":
                self._cue(Cue.TURN_RIGHT)
            else:
                self._cue(Cue.ON_TRACK)  # gentle pat: back on the right heading
            self.direction = direction
            self._last_turn_cue = now
        clearance = sec.center
        lin = 1.0 if clearance > s.caution_distance_m else 0.5
        if direction != "center":
            lin *= 0.6
        out.linear = lin
        out.angular = max(-1.0, min(1.0, desired / 40.0))

    # ------------------------------------------------------------------ status
    def snapshot(self) -> dict:
        return {
            "state": self.state.value,
            "reason": self.reason,
            "route": self.route.to_dict() if self.route else None,
            "exploring": self.exploring,
            "direction": self.direction,
            "target": self.target.to_dict() if self.target else None,
            "top_hazard": self.top_hazard.to_dict() if self.top_hazard else None,
            "decision_hazard": self.decision_hazard.to_dict() if self.decision_hazard else None,
        }
