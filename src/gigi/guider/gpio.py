"""
Tiny GPIO layer shared by tappers, the alert motor, drive and buttons.

Backends:

* ``sim``      - no hardware; values are stored so the dashboard can show them.
* ``gpiod``    - libgpiod v2 Python bindings (Orange Pi 5 Pro, Raspberry Pi 5).
* ``gpiozero`` - Raspberry Pi (BCM pin numbers).
* ``pca9685``  - a spare channel on Gigi's existing PCA9685 servo board
  driving a logic-level MOSFET (full-on / full-off). Output only.

Solenoids and motors must always be switched through a MOSFET or driver with
a flyback diode - never directly from a GPIO pin.
"""

from __future__ import annotations

import logging
import threading
from typing import Optional

logger = logging.getLogger(__name__)

_pca = None
_pca_lock = threading.Lock()


def _get_pca():
    global _pca
    with _pca_lock:
        if _pca is None:
            from gigi.hardware.motors import PCA9685Controller

            _pca = PCA9685Controller()
        return _pca


class OutputPin:
    def __init__(self, driver: str, pin: int, chip: str = "/dev/gpiochip4",
                 active_high: bool = True, name: str = ""):
        self.driver, self.pin, self.name = driver, pin, name or f"pin{pin}"
        self.active_high = active_high
        self.value = False
        self._dev = None
        if pin is None or pin < 0:
            self.driver = "disabled"
            return
        try:
            if driver == "gpiod":
                import gpiod
                from gpiod.line import Direction, Value

                self._Value = Value
                self._dev = gpiod.request_lines(
                    chip, consumer=f"guider-{self.name}",
                    config={pin: gpiod.LineSettings(direction=Direction.OUTPUT,
                                                    output_value=self._level(False))})
            elif driver == "gpiozero":
                from gpiozero import DigitalOutputDevice

                self._dev = DigitalOutputDevice(pin, active_high=active_high, initial_value=False)
            elif driver == "pca9685":
                self._dev = _get_pca()
            elif driver != "sim":
                raise ValueError(f"unknown GPIO driver {driver!r}")
        except Exception as exc:
            logger.error("GPIO %s (%s pin %s) unavailable: %s - simulating", self.name, driver, pin, exc)
            self.driver = "sim"
        self.set(False)

    def _level(self, on: bool):
        level = on if self.active_high else not on
        return self._Value.ACTIVE if level else self._Value.INACTIVE

    def set(self, on: bool) -> None:
        self.value = bool(on)
        try:
            if self.driver == "gpiod":
                self._dev.set_value(self.pin, self._level(on))
            elif self.driver == "gpiozero":
                self._dev.on() if on else self._dev.off()
            elif self.driver == "pca9685":
                lvl = on if self.active_high else not on
                if lvl:
                    self._dev.set_pwm(self.pin, 4096, 0)
                else:
                    self._dev.set_pwm(self.pin, 0, 4096)
        except Exception as exc:
            logger.error("GPIO write failed on %s: %s", self.name, exc)

    def close(self) -> None:
        self.set(False)
        try:
            if self.driver == "gpiod" and self._dev is not None:
                self._dev.release()
            elif self.driver == "gpiozero" and self._dev is not None:
                self._dev.close()
        except Exception:
            pass


class InputPin:
    """A push button. ``pressed()`` is debounced by the caller's polling rate."""

    def __init__(self, driver: str, pin: int, chip: str = "/dev/gpiochip4",
                 active_low: bool = True, name: str = ""):
        self.driver, self.pin, self.name = driver, pin, name or f"pin{pin}"
        self.active_low = active_low
        self.sim_value = False
        self._dev = None
        if pin is None or pin < 0:
            self.driver = "sim"
            return
        try:
            if driver == "gpiod":
                import gpiod
                from gpiod.line import Bias, Direction, Value

                self._Value = Value
                self._dev = gpiod.request_lines(
                    chip, consumer=f"guider-{self.name}",
                    config={pin: gpiod.LineSettings(direction=Direction.INPUT,
                                                    bias=Bias.PULL_UP if active_low else Bias.PULL_DOWN)})
            elif driver == "gpiozero":
                from gpiozero import Button

                self._dev = Button(pin, pull_up=active_low, bounce_time=0.03)
            elif driver != "sim":
                raise ValueError(f"unknown input driver {driver!r}")
        except Exception as exc:
            logger.error("Button %s unavailable: %s - simulating", self.name, exc)
            self.driver = "sim"

    def pressed(self) -> bool:
        try:
            if self.driver == "gpiod":
                active = self._dev.get_value(self.pin) == self._Value.ACTIVE
                return (not active) if self.active_low else active
            if self.driver == "gpiozero":
                return bool(self._dev.is_pressed)
        except Exception as exc:
            logger.error("Button read failed on %s: %s", self.name, exc)
        return self.sim_value

    def close(self) -> None:
        try:
            if self._dev is not None:
                self._dev.release() if self.driver == "gpiod" else self._dev.close()
        except Exception:
            pass


def make_output(driver: str, pin: Optional[int], chip: str, active_high: bool, name: str) -> OutputPin:
    return OutputPin(driver, -1 if pin is None else pin, chip, active_high, name)
