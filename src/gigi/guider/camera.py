"""
Camera sources for Guider-We.

The plan recommends a depth camera: Luxonis OAK-D Pro W (outdoor) or Intel
RealSense D435i (indoor). Both are supported here, plus the existing Gigi
webcam (colour only, monocular distance estimates), a recorded video file, and
a synthetic scene for testing on a laptop with no camera at all.

Every source returns :class:`gigi.guider.types.Frame` with ``depth`` in metres
when available. Hardware SDKs (``depthai``, ``pyrealsense2``) are imported
lazily so the package works without them.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from typing import Optional

import cv2
import numpy as np

from gigi.guider.config import CameraConfig
from gigi.guider.types import Frame

logger = logging.getLogger(__name__)


class CameraSource:
    name = "base"
    has_depth = False

    def start(self) -> None: ...

    def read(self) -> Optional[Frame]:
        raise NotImplementedError

    def stop(self) -> None: ...


# ---------------------------------------------------------------------------
class OakDCamera(CameraSource):
    """Luxonis OAK-D / OAK-D Pro W via DepthAI (aligned colour + stereo depth)."""

    name = "oakd"
    has_depth = True

    def __init__(self, cfg: CameraConfig):
        import depthai as dai  # noqa: F401  (raises ImportError if missing)

        self.cfg = cfg
        self._device = None
        self._q_rgb = None
        self._q_depth = None

    def start(self) -> None:
        import depthai as dai

        p = dai.Pipeline()
        cam = p.create(dai.node.ColorCamera)
        cam.setBoardSocket(dai.CameraBoardSocket.CAM_A)
        cam.setPreviewSize(self.cfg.width, self.cfg.height)
        cam.setInterleaved(False)
        # Keep the full field of view so colour pixels line up with the depth map.
        cam.setPreviewKeepAspectRatio(False)
        cam.setFps(self.cfg.fps)
        left = p.create(dai.node.MonoCamera)
        right = p.create(dai.node.MonoCamera)
        left.setBoardSocket(dai.CameraBoardSocket.CAM_B)
        right.setBoardSocket(dai.CameraBoardSocket.CAM_C)
        for m in (left, right):
            m.setResolution(dai.MonoCameraProperties.SensorResolution.THE_400_P)
            m.setFps(self.cfg.fps)
        stereo = p.create(dai.node.StereoDepth)
        stereo.setDefaultProfilePreset(dai.node.StereoDepth.PresetMode.HIGH_DENSITY)
        stereo.setDepthAlign(dai.CameraBoardSocket.CAM_A)
        stereo.setOutputSize(self.cfg.width, self.cfg.height)
        stereo.setLeftRightCheck(True)
        left.out.link(stereo.left)
        right.out.link(stereo.right)
        x_rgb = p.create(dai.node.XLinkOut)
        x_rgb.setStreamName("rgb")
        cam.preview.link(x_rgb.input)
        x_depth = p.create(dai.node.XLinkOut)
        x_depth.setStreamName("depth")
        stereo.depth.link(x_depth.input)
        self._device = dai.Device(p)
        # OAK-D Pro: turn on the IR dot projector for low-texture surfaces.
        try:
            self._device.setIrLaserDotProjectorIntensity(0.6)
        except Exception:  # non-Pro models have no projector
            pass
        self._q_rgb = self._device.getOutputQueue("rgb", maxSize=2, blocking=False)
        self._q_depth = self._device.getOutputQueue("depth", maxSize=2, blocking=False)
        logger.info("OAK-D camera started")

    def read(self) -> Optional[Frame]:
        rgb = self._q_rgb.get()
        depth = self._q_depth.tryGet()
        color = rgb.getCvFrame()
        d = None
        if depth is not None:
            d = depth.getFrame().astype(np.float32) / 1000.0  # mm -> m
        return Frame(color=color, depth=d, source=self.name)

    def stop(self) -> None:
        if self._device is not None:
            self._device.close()
            self._device = None


# ---------------------------------------------------------------------------
class RealSenseCamera(CameraSource):
    """Intel RealSense D435i via pyrealsense2 (depth aligned to colour)."""

    name = "realsense"
    has_depth = True

    def __init__(self, cfg: CameraConfig):
        import pyrealsense2 as rs  # noqa: F401

        self.cfg = cfg
        self._pipe = None
        self._align = None
        self._scale = 0.001

    def start(self) -> None:
        import pyrealsense2 as rs

        self._pipe = rs.pipeline()
        conf = rs.config()
        conf.enable_stream(rs.stream.color, self.cfg.width, self.cfg.height, rs.format.bgr8, self.cfg.fps)
        conf.enable_stream(rs.stream.depth, self.cfg.width, self.cfg.height, rs.format.z16, self.cfg.fps)
        profile = self._pipe.start(conf)
        self._scale = profile.get_device().first_depth_sensor().get_depth_scale()
        self._align = rs.align(rs.stream.color)
        logger.info("RealSense camera started (depth scale %.4f)", self._scale)

    def read(self) -> Optional[Frame]:
        frames = self._align.process(self._pipe.wait_for_frames(timeout_ms=2000))
        c = frames.get_color_frame()
        d = frames.get_depth_frame()
        if not c:
            return None
        depth = np.asanyarray(d.get_data()).astype(np.float32) * self._scale if d else None
        return Frame(color=np.asanyarray(c.get_data()).copy(), depth=depth, source=self.name)

    def stop(self) -> None:
        if self._pipe is not None:
            self._pipe.stop()
            self._pipe = None


# ---------------------------------------------------------------------------
class WebcamCamera(CameraSource):
    """Any OpenCV camera (Gigi's built-in USB camera). Colour only."""

    name = "webcam"

    def __init__(self, cfg: CameraConfig, path: Optional[str] = None):
        self.cfg = cfg
        self.path = path
        self.cap: Optional[cv2.VideoCapture] = None
        if path:
            self.name = "video"

    def start(self) -> None:
        if self.path:
            self.cap = cv2.VideoCapture(self.path)
        else:
            try:
                from gigi.hardware.camera import open_camera

                port = None if self.cfg.webcam_index < 0 else self.cfg.webcam_index
                self.cap = open_camera(port, self.cfg.width, self.cfg.height)
            except Exception as exc:  # fall back to plain OpenCV
                logger.debug("gigi.hardware.camera unavailable (%s)", exc)
                self.cap = cv2.VideoCapture(max(self.cfg.webcam_index, 0))
        if self.cap is None or not self.cap.isOpened():
            raise RuntimeError(f"Could not open {'video ' + self.path if self.path else 'webcam'}")
        logger.info("%s source started", self.name)

    def read(self) -> Optional[Frame]:
        ok, img = self.cap.read()
        if not ok and self.path:  # loop recorded videos
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, img = self.cap.read()
        if not ok or img is None:
            return None
        if img.shape[1] != self.cfg.width:
            img = cv2.resize(img, (self.cfg.width, self.cfg.height))
        if self.path:
            time.sleep(1.0 / max(self.cfg.fps, 1))
        return Frame(color=img, depth=None, source=self.name)

    def stop(self) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None


# ---------------------------------------------------------------------------
class SyntheticCamera(CameraSource):
    """
    A moving synthetic hallway with depth, for testing with no hardware.

    A box "obstacle" drifts across the corridor and approaches, and an ArUco
    marker (id 1) sits at the end of the hallway as a destination.
    """

    name = "synthetic"
    has_depth = True

    def __init__(self, cfg: CameraConfig):
        self.cfg = cfg
        self.t0 = time.time()
        self._marker = None
        try:
            d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
            self._marker = cv2.aruco.generateImageMarker(d, 1, 80)
        except Exception:
            pass
        # Scenario controls (the web dashboard can toggle these for demos).
        self.obstacle_enabled = True
        self.dropoff_enabled = False

    def read(self) -> Optional[Frame]:
        from gigi.guider.vision.geometry import CameraGeometry

        w, h = self.cfg.width, self.cfg.height
        g = CameraGeometry(self.cfg, w, h)
        t = time.time() - self.t0
        depth = g.ground_depth_map()
        horizon = int(np.clip(g.cy - g.f * math.tan(g.tilt), 0, h - 1))
        img = np.full((h, w, 3), (205, 205, 205), np.uint8)
        img[horizon:] = (125, 120, 120)
        vp = (w // 2, horizon)
        cv2.line(img, (int(w * 0.05), h), vp, (70, 70, 70), 2)
        cv2.line(img, (int(w * 0.95), h), vp, (70, 70, 70), 2)

        def row_for(dist: float, height: float = 0.0) -> int:
            below = math.atan2(g.mount_h - height, dist) - g.tilt
            return int(g.cy + g.f * math.tan(below))

        # Destination: ArUco marker 1 on the end wall, getting closer over 40 s.
        if self._marker is not None:
            md = 7.0 - 6.3 * ((t % 40.0) / 40.0)
            side = int(np.clip(0.45 * g.f / md, 24, h // 3))
            y1 = row_for(md, 0.9) - side // 2  # marker centre 0.9 m high
            x1 = int(w / 2 - side / 2 + 25 * math.sin(t / 5))
            x1 = int(np.clip(x1, 0, w - side - 1))
            pad = max(side // 6, 3)
            y1 = int(np.clip(y1, pad, h - side - pad - 1))
            m = cv2.resize(self._marker, (side, side), interpolation=cv2.INTER_NEAREST)
            cv2.rectangle(img, (x1 - pad, y1 - pad), (x1 + side + pad, y1 + side + pad), (255, 255, 255), -1)
            img[y1:y1 + side, x1:x1 + side] = cv2.cvtColor(m, cv2.COLOR_GRAY2BGR)
            depth[y1 - pad:y1 + side + pad, max(x1 - pad, 0):x1 + side + pad] = md

        # Obstacle: a 1 m tall, 0.5 m wide box that approaches and sways.
        if self.obstacle_enabled:
            dist = 5.0 - 4.4 * ((t % 14.0) / 14.0)
            lateral = 0.6 * math.sin(t / 3.0)
            yb, yt = row_for(dist, 0.0), row_for(dist, 1.0)
            cx = int(g.cx + g.f * lateral / dist)
            half = int(0.25 * g.f / dist)
            x1, x2 = max(cx - half, 0), min(cx + half, w - 1)
            yt, yb = max(yt, 0), min(yb, h - 1)
            if x2 > x1 and yb > yt:
                cv2.rectangle(img, (x1, yt), (x2, yb), (40, 80, 200), -1)
                depth[yt:yb, x1:x2] = dist

        # Drop-off: the floor beyond 1.6 m is 0.5 m lower (curb / step down).
        if self.dropoff_enabled:
            r = row_for(1.6)
            if 0 <= r < h:
                low = CameraGeometry(self.cfg, w, h)
                low.mount_h = g.mount_h + 0.5
                depth[:r] = np.where(depth[:r] < 7.9, low.ground_depth_map()[:r], depth[:r])
                img[r - 4:r + 4] = (0, 215, 255)

        cv2.putText(img, "SYNTHETIC CAMERA", (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
        time.sleep(1.0 / max(self.cfg.fps, 1))
        return Frame(color=img, depth=depth.astype(np.float32), source=self.name)


# ---------------------------------------------------------------------------
def create_camera(cfg: CameraConfig) -> CameraSource:
    """Create and start the configured camera, falling back as needed."""
    order = {
        "auto": ["oakd", "realsense", "webcam", "synthetic"],
        "oakd": ["oakd"],
        "realsense": ["realsense"],
        "webcam": ["webcam"],
        "video": ["video"],
        "synthetic": ["synthetic"],
    }.get(cfg.source, [cfg.source])
    last_err: Exception | None = None
    for kind in order:
        try:
            if kind == "oakd":
                cam: CameraSource = OakDCamera(cfg)
            elif kind == "realsense":
                cam = RealSenseCamera(cfg)
            elif kind == "webcam":
                cam = WebcamCamera(cfg)
            elif kind == "video":
                cam = WebcamCamera(cfg, path=cfg.video_path)
            elif kind == "synthetic":
                cam = SyntheticCamera(cfg)
            else:
                raise ValueError(f"Unknown camera source {kind!r}")
            cam.start()
            logger.info("Using camera source: %s (depth=%s)", cam.name, cam.has_depth)
            return cam
        except Exception as exc:  # try next
            last_err = exc
            logger.info("Camera %s not available: %s", kind, exc)
    raise RuntimeError(f"No camera source available ({last_err})")


class ThreadedCamera:
    """Reads frames on a background thread so the guide loop never blocks."""

    def __init__(self, source: CameraSource):
        self.source = source
        self._lock = threading.Lock()
        self._frame: Optional[Frame] = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="guider-camera", daemon=True)

    def start(self) -> "ThreadedCamera":
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                f = self.source.read()
            except Exception as exc:
                logger.warning("Camera read failed: %s", exc)
                time.sleep(0.2)
                continue
            if f is not None:
                with self._lock:
                    self._frame = f

    def latest(self) -> Optional[Frame]:
        with self._lock:
            return self._frame

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        self.source.stop()
