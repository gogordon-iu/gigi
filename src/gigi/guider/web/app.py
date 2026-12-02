"""
Guider-We web dashboard (Flask).

Open http://<robot-ip>:8080 from a laptop or phone on the same network.

Routes
------
GET  /                  dashboard page
GET  /video.mjpg        live annotated camera stream
GET  /api/state         full robot state (polled by the page)
POST /api/command       {"cmd": "stop"|"go"|"explore"|"cancel"|"emergency"|"clear_emergency"
                         |"goto"|"mode"|"detail"|"training"|"describe"|"read"|"button", "arg": ...}
POST /api/chat          {"text": "take me to room 201"} -> {"reply": ...}
POST /api/haptic        {"cue": "turn_left"}   play one tap pattern
POST /api/sim           {"obstacle": true, "dropoff": false}   synthetic camera only
POST /api/study/start   {"participant": "P03", "condition": "wheel"}
POST /api/study/mark    {"kind": "false_alarm"|"collision"|"near_miss", "note": ""}
GET  /api/config        current configuration (JSON)
"""

from __future__ import annotations

import time

from flask import Flask, Response, jsonify, render_template, request

from gigi.guider.haptics import DESCRIPTIONS, Cue


def create_app(robot) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")

    @app.get("/")
    def index():
        cues = [{"id": c.value, "desc": DESCRIPTIONS[c]} for c in Cue]
        return render_template("guider.html", cues=cues)

    @app.get("/video.mjpg")
    def video():
        def gen():
            last = None
            while True:
                buf = robot.jpeg()
                if buf is not None and buf is not last:
                    last = buf
                    yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + buf + b"\r\n"
                time.sleep(0.05)

        return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")

    @app.get("/api/state")
    def state():
        return jsonify(robot.snapshot())

    @app.post("/api/command")
    def command():
        data = request.get_json(silent=True) or {}
        cmd, arg = data.get("cmd", ""), data.get("arg", "")
        reply = ""
        robot.log.log({"type": "user", "cmd": cmd, "arg": arg, "source": "web"})
        if cmd == "stop":
            robot.user_stop("web")
        elif cmd == "go":
            robot.user_go("web")
        elif cmd == "explore":
            robot.explore()
        elif cmd == "cancel":
            robot.cancel()
        elif cmd == "emergency":
            robot.trigger_emergency("Emergency stop from the dashboard.")
        elif cmd == "clear_emergency":
            robot.clear_emergency()
        elif cmd == "goto":
            reply = robot.goto(str(arg))
            if reply:
                robot.say(reply)
        elif cmd == "mode":
            reply = robot.set_mode(str(arg))
            robot.say(reply)
        elif cmd == "detail":
            robot.set_detail(str(arg))
        elif cmd == "training":
            robot.training()
        elif cmd == "describe":
            reply = robot.describe()
            robot.say(reply)
        elif cmd == "read":
            reply = robot.read_sign()
            robot.say(reply)
        elif cmd == "button":
            try:
                robot.press_button(str(arg))
            except KeyError:
                return jsonify({"ok": False, "error": f"unknown button {arg}"}), 400
        else:
            return jsonify({"ok": False, "error": f"unknown command {cmd!r}"}), 400
        return jsonify({"ok": True, "reply": reply})

    @app.post("/api/chat")
    def chat():
        data = request.get_json(silent=True) or {}
        text = str(data.get("text", "")).strip()
        if not text:
            return jsonify({"ok": False, "error": "empty"}), 400
        return jsonify({"ok": True, "reply": robot.chat(text, source=data.get("source", "web"))})

    @app.post("/api/haptic")
    def haptic():
        data = request.get_json(silent=True) or {}
        try:
            cue = Cue(data.get("cue"))
        except ValueError:
            return jsonify({"ok": False, "error": "unknown cue"}), 400
        robot.haptics.play(cue)
        robot.log.log({"type": "haptic_test", "cue": cue.value})
        return jsonify({"ok": True})

    @app.post("/api/sim")
    def sim():
        data = request.get_json(silent=True) or {}
        ok = robot.set_sim(data.get("obstacle"), data.get("dropoff"))
        return jsonify({"ok": ok})

    @app.post("/api/study/start")
    def study_start():
        data = request.get_json(silent=True) or {}
        path = robot.log.start_session(data.get("participant", "P00"), data.get("condition", "free"))
        return jsonify({"ok": True, "file": str(path)})

    @app.post("/api/study/mark")
    def study_mark():
        data = request.get_json(silent=True) or {}
        kind = data.get("kind", "")
        if kind not in ("false_alarm", "collision", "near_miss", "note"):
            return jsonify({"ok": False, "error": "unknown mark"}), 400
        robot.log.log({"type": f"mark_{kind}", "note": data.get("note", ""),
                       "state": robot.engine.state.value})
        return jsonify({"ok": True, "summary": robot.log.summary()})

    @app.get("/api/config")
    def config():
        return jsonify(robot.cfg.to_dict())

    return app
