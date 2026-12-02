"""
Wheel drive for wheel mode (Variation A / C "Gigi Rover").

Drivers:

* ``motoron`` - Pololu Motoron M2H24v14 (plan's controller) over I2C,
  ``pip install motoron``.
* ``l298n``   - an L298N H-bridge on six GPIO lines (software PWM).
* ``sim``     - logs the commanded wheel speeds (dashboard shows them).
* ``none``    - bag mode hardware; all commands are ignored.

A watchdog stops the motors if commands stop arriving, and ``brake()`` is
called on every emergency and on the physical stop button.
"""

from __future__ import annotations

import logging
import threading
import time

from gigi.guider.config import DriveConfig
from gigi.guider.gpio import OutputPin

logger = logging.getLogger(__name__)


def _clamp(v: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


class DriveBase:
    def __init__(self, cfg: DriveConfig):
        self.cfg = cfg
        self.left = 0.0
        self.right = 0.0
        self.enabled = True
        self._last_cmd = time.time()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._watchdog = threading.Thread(target=self._watch, name="guider-drive-watchdog", daemon=True)
        self._watchdog.start()

    # -- public API -----------------------------------------------------------
    def drive(self, linear: float, angular: float) -> None:
        """linear, angular in [-1, 1] (fractions of full speed)."""
        self._last_cmd = time.time()
        if not self.enabled:
            linear = angular = 0.0
        linear = _clamp(linear) * self.cfg.max_speed
        angular = _clamp(angular) * self.cfg.max_speed * self.cfg.turn_gain
        l, r = _clamp(linear + angular), _clamp(linear - angular)
        if self.cfg.invert_left:
            l = -l
        if self.cfg.invert_right:
            r = -r
        with self._lock:
            self.left, self.right = l, r
            self._apply(l, r)

    def brake(self) -> None:
        with self._lock:
            self.left = self.right = 0.0
            self._apply(0.0, 0.0, brake=True)

    def state(self) -> dict:
        return {"left": round(self.left, 2), "right": round(self.right, 2), "driver": self.name,
                "enabled": self.enabled}

    def close(self) -> None:
        self._stop.set()
        self.brake()

    # -- backend hooks ---------------------------------------------------------
    name = "base"

    def _apply(self, left: float, right: float, brake: bool = False) -> None:  # pragma: no cover
        pass

    def _watch(self) -> None:
        while not self._stop.wait(0.1):
            if (self.left or self.right) and time.time() - self._last_cmd > self.cfg.watchdog_s:
                logger.warning("Drive watchdog: no command for %.1fs - stopping", self.cfg.watchdog_s)
                self.brake()


class SimDrive(DriveBase):
    name = "sim"


class NoDrive(DriveBase):
    name = "none"

    def drive(self, linear: float, angular: float) -> None:
        self._last_cmd = time.time()


class MotoronDrive(DriveBase):
    name = "motoron"

    def __init__(self, cfg: DriveConfig):
        import motoron  # type: ignore

        self.mc = motoron.MotoronI2C(bus=cfg.i2c_bus, address=cfg.motoron_address)
        self.mc.reinitialize()
        self.mc.disable_crc()
        self.mc.clear_reset_flag()
        for ch in (1, 2):
            self.mc.set_max_acceleration(ch, 140)
            self.mc.set_max_deceleration(ch, 300)
        super().__init__(cfg)

    def _apply(self, left: float, right: float, brake: bool = False) -> None:
        try:
            if brake:
                self.mc.set_braking_now(1, 800)
                self.mc.set_braking_now(2, 800)
            else:
                self.mc.set_speed(1, int(left * 800))
                self.mc.set_speed(2, int(right * 800))
        except Exception as exc:
            logger.error("Motoron command failed: %s", exc)


class L298NDrive(DriveBase):
    """Software-PWM L298N. Good enough for a slow indoor prototype."""

    name = "l298n"

    def __init__(self, cfg: DriveConfig):
        pins = list(cfg.l298n_pins)
        names = ["in1", "in2", "ena", "in3", "in4", "enb"]
        self.p = {n: OutputPin("gpiod", pin, cfg.gpio_chip, True, n) for n, pin in zip(names, pins)}
        self._duty = [0.0, 0.0]
        super().__init__(cfg)
        self._pwm = threading.Thread(target=self._pwm_loop, name="guider-l298n-pwm", daemon=True)
        self._pwm.start()

    def _apply(self, left: float, right: float, brake: bool = False) -> None:
        for (a, b), v in ((("in1", "in2"), left), (("in3", "in4"), right)):
            self.p[a].set(v > 0 or brake)
            self.p[b].set(v < 0 or brake)
        self._duty = [1.0 if brake else abs(left), 1.0 if brake else abs(right)]

    def _pwm_loop(self, period: float = 0.02) -> None:
        while not self._stop.is_set():
            dl, dr = self._duty
            self.p["ena"].set(dl > 0.02)
            self.p["enb"].set(dr > 0.02)
            on = min(dl, dr)
            time.sleep(period * on)
            if dl < 0.98:
                self.p["ena"].set(False)
            if dr < 0.98:
                self.p["enb"].set(False)
            time.sleep(period * (1 - on))


def create_drive(cfg: DriveConfig, mode: str) -> DriveBase:
    if mode == "bag" or cfg.driver == "none":
        return NoDrive(cfg)
    try:
        if cfg.driver == "motoron":
            return MotoronDrive(cfg)
        if cfg.driver == "l298n":
            return L298NDrive(cfg)
    except Exception as exc:
        logger.error("Drive %s unavailable (%s) - using simulation", cfg.driver, exc)
    return SimDrive(cfg)
