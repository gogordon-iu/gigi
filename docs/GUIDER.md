# Guider-We — camera-guided Gigi: setup, run and test guide

Guider-We turns Gigi into a guide for blind and visually impaired (BVI) travellers. The camera sees
the path. Gigi leads the traveller and talks to them mostly through **taps on the hand**. A
**separate alert motor** handles emergencies, alerts and the decision phase. Gigi gives a
**"you've arrived" pat** at the destination. You can talk to Gigi out loud, and a **web
dashboard** shows the camera and lets you control and test everything.

Everything below runs on a laptop with **no hardware at all**: the synthetic camera and the
simulated tappers and motors work out of the box. Then you switch on the real parts one at a time.

---

## 1. What's in this version

```
camera (OAK-D Pro W / RealSense D435i / Gigi webcam / synthetic)
   │ colour + depth, ~10 Hz
   ▼
perception  ── YOLO11 detector (people, vehicles, STOP SIGNS, traffic lights + colour,
   │            doors, stairs, curbs, crosswalks, poles …)
   │        ── depth corridor: nearest obstacle left / ahead / right, drop-offs (curbs, steps)
   │        ── ArUco destination markers, sign reading (OCR)
   ▼
decision engine (state machine, confidence check, 3-frame debounce)
   IDLE → GUIDING → DECISION / STOPPED / EMERGENCY → ARRIVED
   ▼                        ▲ stop button, voice, dashboard always win
outputs: wheel motors · L/R/top tappers · ALERT motor · one-line speech · study log
```

| Code | What it does |
|---|---|
| `src/gigi/guider/camera.py` | OAK-D, RealSense, webcam, video file and synthetic camera |
| `src/gigi/guider/vision/` | detector backends (.pt / .onnx / .rknn), geometry, hazards, markers, OCR |
| `src/gigi/guider/decision.py` | guidance and decision state machine |
| `src/gigi/guider/haptics.py` | tap vocabulary, left/right/top tappers and the alert motor |
| `src/gigi/guider/drive.py` | Pololu Motoron, L298N or simulated wheels, with a watchdog |
| `src/gigi/guider/dialogue.py` | conversation: commands, questions, optional LLM |
| `src/gigi/guider/voice.py` | speech output (espeak-ng / pyttsx3 / Gigi voice) and Vosk speech input |
| `src/gigi/guider/web/` | the dashboard (Flask) |
| `src/gigi/guider/study_log.py` | JSONL logs and counts for the user study |
| `tools/guider/` | model download, dataset building, training, RKNN export, markers, hardware test |
| `config/guider.json` | settings (simulation-safe defaults); `guider.robot.example.json` is for the real robot |

---

## 2. Quick start on a laptop (no hardware) — about 5 minutes

```bash
git clone https://github.com/nithsrin-arch/Guider-We.git
```
```bash
cd Guider-We && git checkout claude/wizardly-tesla-xg53hy
```
```bash
python3 -m venv .venv && source .venv/bin/activate
```
```bash
pip install -e . pyyaml
```
If `pip install -e .` fails on `pyaudio` (it needs `portaudio19-dev` on Linux), Guider itself only
needs the following, so you can install just this:
```bash
pip install numpy opencv-python flask flask-cors pyyaml && pip install -e . --no-deps
```
Start it:
```bash
gigi guide --camera synthetic --sim
```
Open **http://localhost:8080** in Chrome or Edge, then try:

1. Type or say (🎤 button) **"take me to the end of hallway"**. The fake hallway has ArUco marker 1 at the end.
2. Watch the state pill change and the **L / R / Top / ALERT** pads flash as cues fire.
3. Tick **Drop-off / curb ahead** under *Synthetic camera*. Gigi stops, enters **DECISION**, buzzes the
   alert motor and waits. Press **GO** (or say "go") to continue.
4. Press **EMERGENCY STOP** or *Press SOS button* to see the emergency flow and the red banner.
5. Tick **Speak Gigi's replies in this browser** to hear the conversation.
6. Click **Tap training** to hear every pattern described and see it played.

Keyboard shortcuts on the dashboard: **Space = STOP**, **G = GO**.

Test with your laptop webcam instead (colour only, so distances come from geometry):
```bash
gigi guide --camera webcam --sim
```

---

## 3. The vision model (stop signs, indoor and outdoor)

Gigi works without a model (depth-only obstacle avoidance), but you want one.

### Option A — ready in 2 minutes: stock YOLO11 (COCO)
Detects person, bicycle, car, motorcycle, bus, truck, **traffic light** (with a red/yellow/green
estimate), **stop sign**, fire hydrant, parking meter, bench, chair, couch, table, plant and
suitcase. On any PC with internet:
```bash
pip install ultralytics
```
```bash
python tools/guider/get_model.py
```
This writes `models/guider/yolo11n.onnx` and its `.names.json`. Use `--size s` for better accuracy.

### Option B — every Guider class with no training: YOLO-World (open vocabulary)
```bash
python tools/guider/get_model.py --open-vocab
```
It bakes all 32 Guider classes, including **door, stairs, curb, crosswalk, pole, elevator and
exit sign**, into `models/guider/guider.onnx`. It is less accurate than option C, but it is a good
way to bootstrap.

### Option C — recommended for the study: fine-tune YOLO11 on indoor + outdoor data
Use a PC with an NVIDIA GPU, or Google Colab.
```bash
pip install ultralytics fiftyone
```
```bash
python tools/guider/prepare_dataset.py --clean --coco 6000 --openimages 6000
```
That downloads COCO and Open Images subsets: people, vehicles, stop signs, traffic lights and signs,
street lights, doors, stairs, benches and furniture. Then add the classes those sets lack. Search
[Roboflow Universe](https://universe.roboflow.com) for *curb*, *crosswalk*, *pothole*, *bollard /
pole* and *wet floor sign*, export each in **YOLOv8** format, and merge it:
```bash
python tools/guider/prepare_dataset.py --yolo ~/Downloads/curb/data.yaml --yolo ~/Downloads/crosswalk/data.yaml
```
Add your own hallway and sidewalk footage. Save frames from the robot camera into a folder, auto-label
them with YOLO-World, then **review the boxes** in Label Studio or Roboflow:
```bash
python tools/guider/prepare_dataset.py --unlabeled data/guider_frames
```
The script prints boxes per class. Any class under ~300 boxes needs more data. Train:
```bash
python tools/guider/train_vision.py --model yolo11s.pt --epochs 120
```
This produces `models/guider/best.pt`, `best.onnx`, `best.names.json` and `metrics.json` with the
per-class mAP. Check **stop_sign, stairs, curb and crosswalk** before you trust the model. The robot
loads `best.*` automatically.

**Orange Pi 5 Pro NPU (faster):** on an x86 Linux PC, run:
```bash
pip install rknn-toolkit2
```
```bash
python tools/guider/export_rknn.py models/guider/best.onnx --calib datasets/guider/images/val
```
Copy `best.rknn` and `best.names.json` to the robot and `pip install rknn-toolkit-lite2` there.

**OAK-D Pro W:** the `.onnx` runs on the robot's CPU. You can also run the model on the camera's
own chip; see Luxonis' "blobconverter" guide.

> Licence note: Ultralytics YOLO is AGPL-3.0. That is fine for a class project. If you publish the
> trained weights alongside this Apache-2.0 repository, check that the licences are compatible.

---

## 4. Robot setup (Orange Pi 5 Pro or Raspberry Pi)

### 4.1 Software
```bash
sudo apt install -y espeak-ng tesseract-ocr python3-venv portaudio19-dev
```
```bash
cd ~ && git clone https://github.com/nithsrin-arch/Guider-We.git && cd Guider-We && git checkout claude/wizardly-tesla-xg53hy
```
```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[guider,guider-robot,guider-ocr]"
```
Depth camera SDK. Install the one you have:
```bash
pip install "depthai<3"
```
```bash
pip install pyrealsense2
```
On the Orange Pi there is no `pyrealsense2` wheel for ARM, so build librealsense from source. On a
Raspberry Pi, use `gpiozero` instead of `gpiod` if you prefer. For OAK-D USB permissions:
```bash
echo 'SUBSYSTEM=="usb", ATTRS{idVendor}=="03e7", MODE="0666"' | sudo tee /etc/udev/rules.d/80-movidius.rules && sudo udevadm control --reload-rules && sudo udevadm trigger
```
Allow your user to use GPIO and I2C without sudo:
```bash
sudo usermod -aG gpio,i2c,dialout $USER
```

### 4.2 Wiring

> **Never drive a solenoid or motor straight from a GPIO pin.** Use a logic-level N-MOSFET (for
> example IRLZ44N or AO3400) per actuator, a **flyback diode** (1N4007) across each solenoid or
> motor, a separate 5 V supply for the actuators, and a **common ground** with the board.

| Part | Connects to | Config key |
|---|---|---|
| Left tapper (Adafruit #2776 solenoid) | MOSFET gate ← GPIO line | `haptics.left_tapper` |
| Right tapper | MOSFET gate ← GPIO line | `haptics.right_tapper` |
| Top tapper (optional, used for "pats") | MOSFET gate ← GPIO line, or -1 | `haptics.top_tapper` |
| **Alert motor** (coin vibration motor or a 3rd stronger solenoid in the palm) | MOSFET gate ← GPIO line | `haptics.alert_motor` |
| Big stop button | GPIO line → button → GND (internal pull-up) | `inputs.stop_button` |
| Go button | same | `inputs.go_button` |
| Ask button ("What's ahead?") | same | `inputs.ask_button` |
| SOS button (optional) | same | `inputs.emergency_button` |
| Dock sensor (variation C, optional) | pogo-pin contact → GND when on the wheel base | `inputs.dock_sense` |
| Motoron M2H24v14 | I2C bus 1 (SDA/SCL), 12 V battery to VIN, motors to M1/M2 | `drive.*` |

Find free GPIO line numbers on the Orange Pi with `gpioinfo` (the `gpiod` driver uses **line offsets
on `/dev/gpiochip4`**, not header pin numbers). The existing DC-motor test
(`src/gigi/verification/hardware/verify_dc_motor.py`) uses lines 10, 11 and 16 on gpiochip4. If an
L298N is wired there, pick other lines for the tappers.

**Easiest option:** drive the tappers and alert motor from **spare channels on Gigi's existing
PCA9685 servo board**. Set `"haptics": {"driver": "pca9685", "left_tapper": 12, "right_tapper": 13,
"alert_motor": 14}`, using whichever channels are free, each into a MOSFET gate.

### 4.3 Configure
```bash
cp config/guider.robot.example.json config/guider.json
```
Then edit `config/guider.json`:
- **pins** (see the table above) and drivers: `sim`, `gpiod`, `gpiozero` or `pca9685`
- **camera**: `hfov_deg` (OAK-D Pro W colour ≈ 120, RealSense D435i ≈ 69, Gigi webcam ≈ 60–70),
  `tilt_deg` (≈ 15), and `mount_height_m` (≈ 0.75 in wheel mode, ≈ 1.3 in bag mode).
  These matter: they turn pixels into metres.
- **drive.driver**: `motoron`, `l298n` or `sim`. Start with `max_speed` at 0.3–0.5.
- **destinations**: name → `{"marker": id}`, `{"object": "elevator"}`, `{"text": "201"}` or
  `{"route": [ ... ]}`.

### 4.4 Bench-test the hardware (robot on a stand, wheels off the ground)
```bash
python tools/guider/test_hardware.py pins
```
```bash
python tools/guider/test_hardware.py taps
```
```bash
python tools/guider/test_hardware.py buttons
```
```bash
python tools/guider/test_hardware.py drive
```
```bash
python tools/guider/test_hardware.py camera
```
`camera` saves an annotated frame to `data/camera_test.jpg` and prints depth stats, detections and
corridor distances. Check that a person 2 m away reads about 2 m.

### 4.5 Run on the robot
```bash
source .venv/bin/activate && gigi guide
```
Open `http://<robot-ip>:8080` from a phone or laptop on the same Wi-Fi (`hostname -I` shows the IP).
Useful flags:

| Flag | Meaning |
|---|---|
| `--camera oakd\|realsense\|webcam\|synthetic\|auto` | pick the camera (default `auto`: OAK-D → RealSense → webcam → synthetic) |
| `--video walk.mp4` | replay a recorded walk through the whole pipeline |
| `--model models/guider/best.onnx` | choose the vision model |
| `--mode wheel\|bag` | wheel mode (motors + taps) or bag mode (taps only) |
| `--sim` | force all actuators and buttons to simulation |
| `--stt vosk` | on-robot speech input (uses `Resources/vosk-model-small-en-us*`) |
| `--tts espeak\|pyttsx3\|gigi\|none` | robot voice |
| `--llm ollama\|openai\|azure` | let an LLM answer open questions such as "what's ahead?" (uses Gigi's existing LLM clients and their env vars) |
| `--port 8080`, `--no-web`, `-v` | dashboard port, headless mode, debug logs |

Start the robot automatically on boot:
```bash
sudo cp Setup/systemd/guider.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now guider
```
Edit `User` and the paths in the service file first. Follow the logs with `journalctl -u guider -f`.

---

## 5. How Gigi talks to the traveller

### 5.1 Hand taps and the alert motor (same in wheel and bag mode)

| Cue | Feels like | When |
|---|---|---|
| Turn left / right | one tap on that side | heading change needed (at most every 1.5 s) |
| Stop | double tap on both sides | obstacle ahead, user stop, entering a decision |
| Unsure — you decide | slow triple tap on both sides | low-confidence detection or blocked path |
| On track (pat) | one soft pat on top | back on the right heading after a turn |
| Waypoint (pat-pat) | left, then right | a waypoint on the route is reached |
| **Arrived** (pat-pat-pat-pat) | left-right-left-right | **destination reached** |
| Ack | short tap on both sides | a command was understood |
| **ALERT** | alert motor: 2 short buzzes | obstacle stop, vehicle nearby |
| **DECISION** | alert motor: 1 long buzz, repeated every 6 s | waiting at a crossing, stairs, curb or unsure spot |
| **EMERGENCY** | alert motor: rapid buzzing + double tap | imminent collision, lost camera, SOS / "help me" |

### 5.2 States and safety rules
- **GUIDING** — Gigi follows the clearest corridor towards the destination's marker, object or sign.
- **DECISION** — at **crossings, stop signs, traffic lights, stairs, curbs and drop-offs**, and for any
  safety-relevant detection below `confident_threshold`, Gigi stops, says what it sees once, buzzes the
  alert motor and **waits for the traveller**. It never says "go" or "safe to cross". After the user
  says "go", the same hazard type is ignored for 10 s.
- **EMERGENCY** — something is closer than 0.5 m in the walking corridor, a vehicle is within 2 m in
  the path, the camera has been lost for more than 1.5 s, or the user pressed SOS or said "help me".
  Motors brake. When the danger clears, Gigi moves to DECISION and still waits for "go".
- **STOPPED** — the stop button, "stop", or the dashboard STOP always wins.
- A hazard must be seen in **3 consecutive frames** (2 for emergencies) before Gigi acts. This keeps
  false alarms down (target: ≤ 1 per route).

### 5.3 Conversation (say it, type it, or use the dashboard mic)

| Say | Gigi does |
|---|---|
| "take me to room 201" / "guide me to the elevator" / "find the exit" / "marker 3" / "study course" | sets the route and starts guiding |
| "explore" / "just walk" | follows the clearest path with no destination |
| "stop" / "wait" · "go" / "continue" | stop / continue (also answers a decision) |
| "what's ahead?" / "is the path clear?" | one- or two-sentence scene description (LLM if configured) |
| "read the sign" | OCR of the sign in view |
| "where am I?" / "how far?" | route status and distance to the target |
| "quiet mode" / "detailed mode" | speak only for safety / describe more |
| "wheel mode" / "bag mode" | switch form factor (bag mode turns the motors off) |
| "teach me the taps" | 2-minute tap training: describes and plays every pattern |
| "help me" / "emergency" | EMERGENCY + red banner on the dashboard |
| "repeat", "help", "thank you", "hello" | the obvious |

---

## 6. Running the user study (plan section 7)

1. Print markers at 15 cm: `python tools/guider/make_markers.py --ids 1 2 3`. Tape them at the
   course waypoints. In **wheel mode, place them about 0.8–1.0 m high**: the camera is tilted down,
   so chest-height markers drop out of view in the last metre. In bag mode, chest height is fine.
   Add them to `destinations` (the default config has `"study course": marker 1 → 2 → 3`).
2. On the dashboard, under **User study log**, enter the participant ID, pick the condition
   (cane only / wheel / bag), and click **New session**.
3. Run **Tap training** with the participant first. Afterwards, ask what each pattern means
   (target ≥ 85% correct).
4. During the run, the spotter uses **False alarm / Near miss / Collision** to mark events.
5. Each session is written to `data/guider_logs/<time>_<participant>_<condition>.jsonl`. It contains
   every state change, hazard, cue, spoken line and mark. The dashboard table shows the counts
   (stops, unsure cues, decisions, emergencies, arrivals, marked false alarms, near misses and
   collisions) for your results table. Analyse with pandas: `pd.read_json(path, lines=True)`.

---

## 7. Tests

```bash
python -m unittest tests/test_guider.py
```
25 tests cover geometry and drop-off maths, hazard rules (stop sign, uncertain crosswalk, vehicles),
ONNX decoding, the decision engine (debounce, decision and emergency flows, waypoints, arrival pat,
stop override, camera loss), haptics, dialogue intents, destinations, and the web API. No hardware
is needed.

---

## 8. Troubleshooting

| Symptom | Fix |
|---|---|
| `model: none` on the dashboard | no file in `models/guider/` — run `tools/guider/get_model.py` or pass `--model` |
| Distances are clearly wrong (webcam) | set `camera.hfov_deg`, `tilt_deg` and `mount_height_m` correctly |
| Too many stops or false alarms | raise `safety.confirm_frames` (3 → 4), lower `caution_distance_m`, raise `vision.confident_threshold` only if the model is good |
| Gigi says "I'm not sure" a lot | the model is uncertain on that class: add training data for it (section 3C) |
| GPIO "unavailable — simulating" in the log | wrong chip or line, or a permissions problem: run `gpioinfo` and check you're in the `gpio` group |
| No robot voice | `sudo apt install espeak-ng`, or use the "speak in browser" checkbox |
| Mic button does nothing | use Chrome or Edge. Speech recognition in the browser needs `localhost` or HTTPS, so on a phone use `--stt vosk` on the robot instead |
| Marker never "arrived" | the marker must be within `arrive_m` (default 1 m) and in view: check its height (section 6) |

**Safety:** this is a research prototype. Always run studies with a spotter beside the participant,
keep the white cane in use, start with low `drive.max_speed`, and test the physical stop button
before every session.
