"""
Configuration for Guider-We, the camera-guided Gigi for blind and visually
impaired (BVI) travelers.

All tunable values live in one dataclass tree so the same code can run on the
robot (real camera, tappers, motors) or on a laptop (webcam or synthetic
camera, simulated actuators). Values are loaded from a JSON file
(``config/guider.json`` by default) and can be overridden on the command line.

Only keys present in the JSON file are applied; everything else keeps the
defaults below, so a config file can be as small as ``{"mode": "bag"}``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "guider.json"
DEFAULT_LOG_DIR = PROJECT_ROOT / "data" / "guider_logs"


@dataclass
class CameraConfig:
    # "auto" tries oakd -> realsense -> webcam -> synthetic.
    source: str = "auto"  # auto | oakd | realsense | webcam | video | synthetic
    webcam_index: int = -1  # -1 = scan for the first working camera
    video_path: str = ""  # used when source == "video"
    width: int = 640
    height: int = 480
    fps: int = 15
    # Horizontal field of view in degrees; used for monocular distance and
    # bearing estimates when no depth stream is available.
    hfov_deg: float = 70.0
    # Camera tilt below horizontal (plan: ~15 deg so the ground 0.5-3 m is visible).
    tilt_deg: float = 15.0
    # Height of the camera lens above the ground in metres (wheel mode ~0.75,
    # bag mode ~1.3 at chest height).
    mount_height_m: float = 0.75


@dataclass
class VisionConfig:
    # Path to a YOLO model. ".pt" uses Ultralytics, ".onnx" uses OpenCV DNN
    # (no torch needed), ".rknn" uses the RK3588 NPU. Leave empty to auto-pick
    # from models/guider/ (best.* first, then yolo11n.*).
    model_path: str = ""
    # Detections below this confidence are ignored entirely.
    min_confidence: float = 0.35
    # Detections between min_confidence and this value are "uncertain": the
    # robot stops and says it is unsure instead of acting on them (plan R3/R6).
    confident_threshold: float = 0.6
    iou_threshold: float = 0.45
    input_size: int = 640
    # Run the detector every N frames (1 = every frame).
    detect_every_n: int = 1
    # Enable OCR for "read the sign" (needs pytesseract or easyocr).
    enable_ocr: bool = True
    # ArUco dictionary used for destination / waypoint markers.
    aruco_dict: str = "DICT_4X4_50"
    aruco_marker_size_m: float = 0.15


@dataclass
class SafetyConfig:
    # Anything closer than this in the walking corridor is an emergency stop.
    emergency_distance_m: float = 0.5
    # Obstacle in the corridor closer than this -> stop cue.
    stop_distance_m: float = 1.2
    # Obstacle closer than this -> steer around it.
    caution_distance_m: float = 2.5
    # Width of the walking corridor (metres) checked in front of the user.
    corridor_width_m: float = 0.9
    # A hazard must be seen in this many consecutive frames before the robot
    # acts on it. Keeps false alarms (plan: <= 1 per route) down.
    confirm_frames: int = 3
    # A hazard must be absent this many frames before it is cleared.
    clear_frames: int = 5
    # Seconds without a camera frame before the robot treats it as an emergency.
    camera_timeout_s: float = 1.5
    # Seconds the robot waits in the decision phase before re-prompting.
    decision_reprompt_s: float = 6.0
    # Ground-plane drop detection (needs depth): a depth jump larger than this
    # in the lower image band is treated as a curb or step down.
    dropoff_jump_m: float = 0.35


@dataclass
class HapticsConfig:
    # Driver for the tappers and alert motor: sim | gpiod | gpiozero | pca9685
    driver: str = "sim"
    gpio_chip: str = "/dev/gpiochip4"
    # Line offsets (gpiod), BCM pin numbers (gpiozero) or PCA9685 channels.
    left_tapper: int = 10
    right_tapper: int = 11
    top_tapper: int = -1  # optional third tapper; -1 disables it
    # The separate emergency / alert / decision motor (vibration motor or a
    # stronger solenoid in the palm of the grip).
    alert_motor: int = 16
    active_high: bool = True
    # Solenoid on-time for one tap. Adafruit #2776 needs ~30-60 ms.
    tap_ms: int = 45
    gap_ms: int = 140
    # Safety cap: no single actuator is ever held on longer than this.
    max_on_ms: int = 1500
    # Scales all alert-motor pulse lengths (0.5 = gentler, 1.5 = stronger).
    alert_intensity: float = 1.0


@dataclass
class DriveConfig:
    # sim | motoron | l298n | none   ("none" = bag mode hardware, no wheels)
    driver: str = "sim"
    i2c_bus: int = 1
    motoron_address: int = 16
    gpio_chip: str = "/dev/gpiochip4"
    # L298N lines: left IN1, IN2, ENA; right IN3, IN4, ENB.
    l298n_pins: list = field(default_factory=lambda: [10, 11, 16, 12, 13, 17])
    max_speed: float = 0.6  # fraction of full motor speed while guiding
    turn_gain: float = 0.8
    watchdog_s: float = 0.5  # motors stop if no command arrives in this time
    invert_left: bool = False
    invert_right: bool = False


@dataclass
class InputConfig:
    # Physical buttons on the handle/strap: sim | gpiod | gpiozero
    driver: str = "sim"
    gpio_chip: str = "/dev/gpiochip4"
    stop_button: int = -1  # big tactile stop/override button
    go_button: int = -1  # "go" / confirm in the decision phase
    ask_button: int = -1  # "What's ahead?" / "Read the sign"
    emergency_button: int = -1  # optional separate SOS button
    # Dock sensor (Variation C): reads "pressed" when docked on the wheel base.
    dock_sense: int = -1
    active_low: bool = True  # buttons wired to ground with pull-ups


@dataclass
class VoiceConfig:
    # TTS: auto | gigi | espeak | pyttsx3 | none
    tts: str = "auto"
    # STT: none | vosk | gigi. The web dashboard microphone always works.
    stt: str = "none"
    vosk_model_path: str = ""
    rate_wpm: int = 175
    # Minimum seconds between two identical spoken messages.
    repeat_cooldown_s: float = 6.0
    # LLM used for open questions ("What's ahead?"): none | ollama | openai | azure
    llm: str = "none"


@dataclass
class GuiderConfig:
    mode: str = "wheel"  # wheel | bag
    detail: str = "detailed"  # quiet | detailed
    loop_hz: float = 10.0
    camera: CameraConfig = field(default_factory=CameraConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    haptics: HapticsConfig = field(default_factory=HapticsConfig)
    drive: DriveConfig = field(default_factory=DriveConfig)
    inputs: InputConfig = field(default_factory=InputConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    # Named destinations: name -> {"marker": id} | {"object": class} | {"text": "201"}
    destinations: dict = field(default_factory=dict)
    log_dir: str = str(DEFAULT_LOG_DIR)

    # ------------------------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    def update(self, data: dict[str, Any]) -> None:
        """Merge a (possibly partial) nested dict into this config."""
        _merge(self, data)

    @classmethod
    def load(cls, path: str | Path | None = None) -> "GuiderConfig":
        cfg = cls()
        p = Path(path) if path else DEFAULT_CONFIG_PATH
        if p.exists():
            try:
                cfg.update(json.loads(p.read_text()))
                logger.info("Loaded Guider config from %s", p)
            except (OSError, ValueError) as exc:
                logger.error("Could not read %s (%s); using defaults", p, exc)
        elif path:
            logger.warning("Config file %s not found; using defaults", p)
        return cfg

    def save(self, path: str | Path | None = None) -> Path:
        p = Path(path) if path else DEFAULT_CONFIG_PATH
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2))
        return p


def _merge(obj: Any, data: dict[str, Any]) -> None:
    names = {f.name for f in fields(obj)}
    for key, value in data.items():
        if key.startswith("_"):
            continue  # comments
        if key not in names:
            logger.warning("Ignoring unknown config key %r", key)
            continue
        current = getattr(obj, key)
        if is_dataclass(current) and isinstance(value, dict):
            _merge(current, value)
        else:
            setattr(obj, key, value)
