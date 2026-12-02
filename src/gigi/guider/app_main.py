"""Command-line launcher for Guider-We (``gigi guide`` / ``python -m gigi.guider``)."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading

logger = logging.getLogger("gigi.guider")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gigi guide", description="Guider-We camera-guided Gigi")
    add_arguments(p)
    return p


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", default=None, help="JSON config (default: config/guider.json)")
    p.add_argument("--camera", default=None,
                   choices=["auto", "oakd", "realsense", "webcam", "video", "synthetic"],
                   help="Camera source override")
    p.add_argument("--video", default=None, help="Video file to replay (implies --camera video)")
    p.add_argument("--model", default=None, help="Vision model (.pt / .onnx / .rknn)")
    p.add_argument("--mode", default=None, choices=["wheel", "bag"], help="Wheel or bag mode")
    p.add_argument("--sim", action="store_true",
                   help="Simulate all hardware (tappers, alert motor, wheels, buttons)")
    p.add_argument("--host", default="0.0.0.0", help="Dashboard host")
    p.add_argument("--port", type=int, default=8080, help="Dashboard port")
    p.add_argument("--no-web", action="store_true", help="Run without the dashboard")
    p.add_argument("--tts", default=None, help="TTS backend: auto|espeak|pyttsx3|gigi|none")
    p.add_argument("--stt", default=None, help="Speech input: none|vosk")
    p.add_argument("--llm", default=None, help="LLM for open questions: none|ollama|openai|azure")
    p.add_argument("--verbose", "-v", action="store_true")


def run(args: argparse.Namespace) -> None:
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    from gigi.guider.config import GuiderConfig
    from gigi.guider.runtime import GuiderRobot

    cfg = GuiderConfig.load(args.config)
    if args.video:
        cfg.camera.source, cfg.camera.video_path = "video", args.video
    elif args.camera:
        cfg.camera.source = args.camera
    if args.model:
        cfg.vision.model_path = args.model
    if args.mode:
        cfg.mode = args.mode
    if args.sim:
        cfg.haptics.driver = cfg.drive.driver = cfg.inputs.driver = "sim"
    if args.tts:
        cfg.voice.tts = args.tts
    if args.stt:
        cfg.voice.stt = args.stt
    if args.llm:
        cfg.voice.llm = args.llm

    robot = GuiderRobot(cfg).start()
    stop = threading.Event()

    def shutdown(*_):
        stop.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        if args.no_web:
            logger.info("Guider running without dashboard. Ctrl-C to quit.")
            stop.wait()
        else:
            from gigi.guider.web.app import create_app

            app = create_app(robot)
            logger.info("Dashboard: http://%s:%d", "localhost" if args.host == "0.0.0.0" else args.host,
                        args.port)
            threading.Thread(target=lambda: app.run(host=args.host, port=args.port, threaded=True,
                                                    use_reloader=False),
                             daemon=True, name="guider-web").start()
            stop.wait()
    finally:
        logger.info("Shutting down Guider")
        robot.stop()


def main(argv=None) -> None:
    run(build_parser().parse_args(argv))


if __name__ == "__main__":
    main(sys.argv[1:])
