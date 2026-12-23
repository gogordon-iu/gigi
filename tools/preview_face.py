#!/usr/bin/env python3
"""Interactive local preview, demo reel, and contact-sheet generator for Gigi's face.

Usage:
    # Interactive window (default): click/move mouse for eye gaze, keys for emotions
    python tools/preview_face.py

    # Automated demo showcase (all emotions, blends, blinks, lip-sync)
    python tools/preview_face.py --demo

    # Headless high-res contact sheets + CPU performance benchmark
    python tools/preview_face.py --contact-sheet <output_dir>
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from gigi.expression.face_renderer import ProceduralFaceRenderer
from gigi.expression.face_rig import (
    EMOTION_NAMES,
    VISEME_NAMES,
    FaceAnimator,
)


def _quick_text_to_visemes(text: str) -> list[str]:
    """Import ``text_to_visemes`` lazily so startup avoids heavy TTS imports."""
    from gigi.expression.visemes import text_to_visemes

    return text_to_visemes(text)


EMOTION_HOTKEYS: dict[int, str] = {
    ord("1"): "neutral",
    ord("2"): "happy",
    ord("3"): "excited",
    ord("4"): "sad",
    ord("5"): "curious",
    ord("6"): "surprised",
    ord("7"): "smug",
    ord("8"): "shy",
    ord("9"): "afraid",
    ord("0"): "angry",
    ord("c"): "confused",
    ord("t"): "thinking",
    ord("z"): "sleepy",
    ord("p"): "proud",
    ord("l"): "love",
    ord("d"): "disgusted",
    ord("k"): "playful",
    ord("i"): "listening",
}


def _draw_tile_label(img: np.ndarray, label: str, sublabel: str = "") -> np.ndarray:
    out = img.copy()
    h, w = out.shape[:2]
    bar_h = max(46 if sublabel else 36, int(h * (0.19 if sublabel else 0.14)))
    overlay = out.copy()
    cv2.rectangle(overlay, (0, h - bar_h), (w, h), (34, 24, 38), -1)
    out = cv2.addWeighted(overlay, 0.84, out, 0.16, 0)
    cv2.putText(
        out,
        label,
        (12, h - bar_h + int(bar_h * (0.44 if sublabel else 0.68))),
        cv2.FONT_HERSHEY_SIMPLEX,
        max(0.56, w / 620.0),
        (255, 245, 236),
        2,
        cv2.LINE_AA,
    )
    if sublabel:
        cv2.putText(
            out,
            sublabel,
            (12, h - 10),
            cv2.FONT_HERSHEY_SIMPLEX,
            max(0.38, w / 960.0),
            (225, 200, 195),
            1,
            cv2.LINE_AA,
        )
    cv2.rectangle(out, (0, 0), (w - 1, h - 1), (210, 190, 178), 1)
    return out


def _make_grid(tiles: list[np.ndarray], cols: int, title: str) -> np.ndarray:
    if not tiles:
        raise ValueError("tiles must not be empty")
    th, tw = tiles[0].shape[:2]
    rows = (len(tiles) + cols - 1) // cols
    header_h = 56
    canvas = np.full((header_h + rows * th, cols * tw, 3), (246, 232, 220), dtype=np.uint8)
    cv2.putText(
        canvas,
        title,
        (22, 38),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.05,
        (46, 32, 48),
        2,
        cv2.LINE_AA,
    )
    for idx, tile in enumerate(tiles):
        r = idx // cols
        c = idx % cols
        y0 = header_h + r * th
        x0 = c * tw
        canvas[y0 : y0 + th, x0 : x0 + tw] = tile
    return canvas


def generate_contact_sheets(output_dir: Path, theme: str = "gigi") -> None:
    """Render high-res emotion & viseme/blend contact sheets and run CPU benchmark."""
    output_dir.mkdir(parents=True, exist_ok=True)
    tile_w, tile_h = 440, 264
    renderer = ProceduralFaceRenderer(width=tile_w, height=tile_h, theme=theme)
    animator = FaceAnimator(initial_emotion="neutral", autonomous_idle=False, seed=42)

    # 1. All 18 emotions contact sheet (6 x 3)
    emotion_tiles: list[np.ndarray] = []
    for name in EMOTION_NAMES:
        animator.clear_viseme()
        animator.clear_gaze()
        animator.set_emotion(name)
        params = animator.snap_to_target()
        frame = renderer.render(params, t=0.45)
        emotion_tiles.append(_draw_tile_label(frame, name.upper()))

    sheet_emotions = _make_grid(
        emotion_tiles,
        cols=6,
        title=f"Gigi Procedural Face - All {len(EMOTION_NAMES)} Emotions (theme: {theme})",
    )
    emo_path = output_dir / "emotions_contact_sheet.png"
    cv2.imwrite(str(emo_path), sheet_emotions)

    # 2. All 10 visemes + 6 expressive blends & emotion-speaking combos (4 x 4)
    vb_tiles: list[np.ndarray] = []
    for vis in VISEME_NAMES:
        animator.clear_gaze()
        animator.set_emotion("neutral")
        if vis == "SIL":
            animator.clear_viseme()
            sub = "rest / neutral"
        else:
            animator.set_viseme(vis, openness=0.95)
            sub = "phonetic viseme"
        params = animator.snap_to_target()
        frame = renderer.render(params, t=0.35)
        vb_tiles.append(_draw_tile_label(frame, f"VISEME: {vis}", sub))

    combos: list[tuple[str, str, dict[str, float], str | None]] = [
        ("HAPPY + SHY", "blend 60/40", {"happy": 0.6, "shy": 0.4}, None),
        ("CURIOUS + SMUG", "blend 55/45", {"curious": 0.55, "smug": 0.45}, None),
        ("SURPRISED + HAPPY", "blend 50/50", {"surprised": 0.5, "happy": 0.5}, None),
        ("SAD + AFRAID", "blend 60/40", {"sad": 0.6, "afraid": 0.4}, None),
        ("HAPPY + AA", "speaking happily", {"happy": 1.0}, "AA"),
        ("SAD + OH", "speaking sadly", {"sad": 1.0}, "OH"),
    ]
    for label, sub, weights, vis in combos:
        animator.clear_gaze()
        animator.blend_emotions(weights)
        if vis:
            animator.set_viseme(vis, openness=0.92)
        else:
            animator.clear_viseme()
        params = animator.snap_to_target()
        frame = renderer.render(params, t=0.45)
        vb_tiles.append(_draw_tile_label(frame, label, sub))

    sheet_vb = _make_grid(
        vb_tiles,
        cols=4,
        title=f"Gigi Procedural Face - {len(VISEME_NAMES)} Visemes & Expressive Blends",
    )
    vb_path = output_dir / "visemes_and_blends_sheet.png"
    cv2.imwrite(str(vb_path), sheet_vb)

    # 3. CPU Rendering Benchmark
    print(f"Saved: {emo_path}")
    print(f"Saved: {vb_path}")
    print("\n--- CPU Rendering Benchmark (120 frames, mixed emotions & visemes) ---")
    test_sequence = [
        ("happy", "AA"),
        ("curious", "OH"),
        ("shy", "SIL"),
        ("afraid", "IH"),
        ("smug", "EE"),
        ("sad", "OO"),
    ]
    for bw, bh in ((800, 480), (1280, 720)):
        bench_renderer = ProceduralFaceRenderer(width=bw, height=bh, theme=theme)
        bench_anim = FaceAnimator(initial_emotion="neutral", autonomous_idle=True, seed=7)
        # Warm-up
        bench_renderer.render(bench_anim.step(1.0 / 30.0), t=0.0)
        times_ms: list[float] = []
        for i in range(120):
            emo, vis = test_sequence[i % len(test_sequence)]
            bench_anim.set_emotion(emo)
            if vis == "SIL":
                bench_anim.clear_viseme()
            else:
                bench_anim.set_viseme(vis, openness=0.88)
            t0 = time.perf_counter()
            params = bench_anim.step(1.0 / 30.0)
            bench_renderer.render(params, t=i / 30.0)
            times_ms.append((time.perf_counter() - t0) * 1000.0)
        arr = np.array(times_ms)
        mean_ms = float(np.mean(arr))
        p95_ms = float(np.percentile(arr, 95))
        fps_eq = 1000.0 / max(mean_ms, 1e-6)
        print(f"  {bw}x{bh}: mean={mean_ms:.2f} ms/frame | p95={p95_ms:.2f} ms | ~{fps_eq:.1f} FPS max")


def run_interactive(demo: bool = False, theme: str = "gigi") -> None:
    """Launch an interactive live OpenCV preview window (or automated demo reel)."""
    win_name = "Gigi Face Preview"
    w, h = 960, 576
    cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win_name, w, h)

    renderer = ProceduralFaceRenderer(width=w, height=h, theme=theme)
    animator = FaceAnimator(initial_emotion="neutral", autonomous_idle=True)
    show_hud = True

    mouse_state = {"active": False, "x": 0.0, "y": 0.0}

    def on_mouse(event: int, x: int, y: int, flags: int, param: object) -> None:
        if demo:
            return
        if event == cv2.EVENT_MOUSEMOVE:
            mouse_state["active"] = True
            mouse_state["x"] = (x / max(1, w) - 0.5) * 2.0
            mouse_state["y"] = (y / max(1, h) - 0.5) * 2.0
            animator.set_gaze(mouse_state["x"], mouse_state["y"], smooth=True)
        elif event == cv2.EVENT_RBUTTONDOWN:
            mouse_state["active"] = False
            animator.clear_gaze()

    cv2.setMouseCallback(win_name, on_mouse)

    # Demo speech timeline
    sample_sentence = "Hello friend! I am Gigi, and I am so happy to meet you today!"
    sample_visemes = _quick_text_to_visemes(sample_sentence)
    speak_start: float | None = None
    speak_duration = 3.2

    demo_script = [
        ("neutral", 1.4, None),
        ("happy", 1.6, "Hi there! I am Gigi!"),
        ("excited", 1.6, "I can smile, laugh, and speak!"),
        ("curious", 1.6, "Wait... what is that cool thing?"),
        ("surprised", 1.5, "Whoa! That is amazing!"),
        ("smug", 1.6, "Pretty clever, right?"),
        ("shy", 1.6, "Oh, stop it, you are making me blush!"),
        ("sad", 1.6, "Aww, I am sorry to hear that."),
        ("afraid", 1.5, "Eek! What was that loud noise?"),
        ("angry", 1.4, "Hey, that is not very nice!"),
        ("confused", 1.5, "Hmm, I am a bit confused."),
        ("thinking", 1.5, "Let me think about this..."),
        ("playful", 1.5, "Gotcha! Just teasing!"),
        ("love", 1.5, "You are the best friend ever!"),
        ("proud", 1.4, "We did it together!"),
        ("sleepy", 1.5, "Time for a little nap..."),
    ]
    demo_idx = 0
    demo_step_start = time.monotonic()
    last_t = time.monotonic()
    fps_smooth = 30.0
    active_label = "neutral"

    if demo:
        emo, _, line = demo_script[0]
        animator.set_emotion(emo)
        active_label = emo
        if line:
            sample_sentence = line
            sample_visemes = _quick_text_to_visemes(line)
            speak_start = time.monotonic()

    print("Controls: 1-0, c, t, z, p, l, d, k, i = emotions | Space = speak | B = blink | W = wink | H = HUD | Q/Esc = quit")
    print("Mouse move = eye tracking | Right-click = reset gaze")

    try:
        while True:
            now = time.monotonic()
            dt = max(1e-4, min(0.1, now - last_t))
            last_t = now
            fps_inst = 1.0 / dt
            fps_smooth = fps_smooth * 0.9 + fps_inst * 0.1

            # Automated demo progression
            if demo:
                emo, dur, line = demo_script[demo_idx]
                if now - demo_step_start >= dur:
                    demo_idx = (demo_idx + 1) % len(demo_script)
                    demo_step_start = now
                    emo, dur, line = demo_script[demo_idx]
                    animator.set_emotion(emo, transition_s=0.28)
                    active_label = emo
                    if line:
                        sample_sentence = line
                        sample_visemes = _quick_text_to_visemes(line)
                        speak_start = now
                        speak_duration = max(1.1, dur * 0.78)
                    else:
                        speak_start = None
                        animator.clear_viseme()

            # Update lip-sync viseme if speaking
            if speak_start is not None:
                el = now - speak_start
                if el >= speak_duration:
                    speak_start = None
                    animator.clear_viseme()
                else:
                    idx = min(
                        len(sample_visemes) - 1,
                        int((el / speak_duration) * len(sample_visemes)),
                    )
                    v_tok = sample_visemes[idx]
                    if v_tok == "SIL":
                        animator.clear_viseme()
                    else:
                        animator.set_viseme(v_tok, openness=0.90)

            params = animator.step(dt)
            frame = renderer.render(params, t=now)

            if show_hud:
                st = animator.get_state_summary()
                hud_top = f"Emotion: {st['emotion']}  |  Viseme: {st['viseme']}  |  {fps_smooth:.0f} FPS"
                cv2.putText(frame, hud_top, (14, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (60, 44, 62), 2, cv2.LINE_AA)
                if speak_start is not None:
                    cv2.putText(
                        frame,
                        f'"{sample_sentence}"',
                        (14, h - 18),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        (70, 48, 66),
                        2,
                        cv2.LINE_AA,
                    )
                else:
                    hint = "Keys: 1-0 c t z p l d k i | Space: speak | B: blink | W: wink | H: HUD | Q: quit"
                    cv2.putText(frame, hint, (14, h - 16), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (115, 92, 100), 1, cv2.LINE_AA)

            cv2.imshow(win_name, frame)
            key = cv2.waitKey(16) & 0xFF
            if key in (ord("q"), 27):
                break
            elif key == ord("h"):
                show_hud = not show_hud
            elif key == ord("b"):
                animator.trigger_blink(True, True)
            elif key == ord("w"):
                animator.trigger_blink(False, True)
            elif key == ord(" "):
                sample_sentence = "Hello friend! I am Gigi, and I am so happy to meet you today!"
                sample_visemes = _quick_text_to_visemes(sample_sentence)
                speak_start = time.monotonic()
                speak_duration = 3.2
            elif key in EMOTION_HOTKEYS:
                demo = False
                emo = EMOTION_HOTKEYS[key]
                animator.set_emotion(emo, transition_s=0.26)
                active_label = emo
    finally:
        cv2.destroyAllWindows()


def main() -> int:
    parser = argparse.ArgumentParser(description="Preview Gigi's procedural expressive face.")
    parser.add_argument(
        "--contact-sheet",
        type=str,
        default=None,
        help="Output directory for headless emotion & viseme contact sheet PNGs.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run automated demo reel of emotions, blinks, and lip-sync.",
    )
    parser.add_argument(
        "--theme",
        type=str,
        default="gigi",
        choices=("gigi", "fuzzy", "tutti"),
        help="Visual color theme to preview.",
    )
    args = parser.parse_args()

    if args.contact_sheet:
        generate_contact_sheets(Path(args.contact_sheet), theme=args.theme)
    else:
        run_interactive(demo=args.demo, theme=args.theme)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
