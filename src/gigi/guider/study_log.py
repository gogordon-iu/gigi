"""
Session logging for the user study (plan section 7).

Every state change, hazard, haptic cue, spoken line, user command and
experimenter mark is written as one JSON line to
``data/guider_logs/<timestamp>_<participant>_<condition>.jsonl``.
``summary()`` gives the counts the evaluation table needs: stops, "unsure"
cues, emergencies, decisions, arrivals, and experimenter-marked false alarms,
collisions and near-misses.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Optional


class StudyLogger:
    def __init__(self, log_dir: str):
        self.dir = Path(log_dir)
        self.participant = "P00"
        self.condition = "free"
        self.path: Optional[Path] = None
        self._fh = None
        self._lock = threading.Lock()
        self.counts: Counter = Counter()
        self.started = time.time()
        self.recent: list[dict] = []

    def start_session(self, participant: str = "P00", condition: str = "free") -> Path:
        with self._lock:
            if self._fh:
                self._fh.close()
            self.participant, self.condition = participant or "P00", condition or "free"
            self.dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            safe = lambda s: "".join(ch for ch in s if ch.isalnum() or ch in "-_")  # noqa: E731
            self.path = self.dir / f"{stamp}_{safe(self.participant)}_{safe(self.condition)}.jsonl"
            self._fh = self.path.open("a", encoding="utf-8")
            self.counts = Counter()
            self.started = time.time()
        self.log({"type": "session_start", "participant": self.participant, "condition": self.condition})
        return self.path

    def log(self, event: dict) -> None:
        e = {"t": round(time.time(), 3), "elapsed_s": round(time.time() - self.started, 2), **event}
        kind = event.get("type", "event")
        if kind == "cue":
            self.counts[f"cue_{event.get('cue')}"] += 1
        elif kind == "state":
            self.counts[f"state_{event.get('to')}"] += 1
        else:
            self.counts[kind] += 1
        with self._lock:
            self.recent.append(e)
            del self.recent[:-100]
            if self._fh:
                self._fh.write(json.dumps(e) + "\n")
                self._fh.flush()

    def summary(self) -> dict:
        c = self.counts
        return {
            "participant": self.participant,
            "condition": self.condition,
            "file": str(self.path) if self.path else None,
            "duration_s": round(time.time() - self.started, 1),
            "stops": c["cue_stop"],
            "unsure_cues": c["cue_unsure"],
            "decisions": c["state_DECISION"],
            "emergencies": c["state_EMERGENCY"],
            "arrivals": c["arrived"],
            "false_alarms_marked": c["mark_false_alarm"],
            "collisions_marked": c["mark_collision"],
            "near_misses_marked": c["mark_near_miss"],
            "user_commands": c["user"] + c["chat"],
        }

    def close(self) -> None:
        with self._lock:
            if self._fh:
                self._fh.close()
                self._fh = None
