"""Tests for Gigi's upgraded English-only, zero-YOLO, VLM-unified AI stack.

Covers:
  - KittenTTSWrapper offline synthesis (24 kHz finite float32 waveform)
  - End-to-end KittenTTS -> resample 24k->16k -> MoonshineTranscriber round-trip
  - Conversation.clean_response <think>...</think> stripping
  - encode_frame_to_base64 & Conversation.get_vision_response multimodal payload
  - story_game.identify_prop_with_vlm, capture_prop_frame, and zero YOLO references
  - Setup/rkllm_vlm_server/vlm_flask_server.py Flask routes with fake bridge
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from scipy import signal

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = str(PROJECT_ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


class TestKittenAndMoonshineOffline(unittest.TestCase):
    """Offline end-to-end TTS -> STT verification using staged weights."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.kitten_dir = PROJECT_ROOT / "Resources" / "kittentts" / "kitten-tts-nano-0.8-int8"
        cls.moonshine_dir = PROJECT_ROOT / "Resources" / "moonshine" / "en-small-streaming"

    def test_kittentts_and_moonshine_round_trip(self) -> None:
        if not self.kitten_dir.is_dir():
            self.skipTest("Staged KittenTTS weights not found")
        if not self.moonshine_dir.is_dir():
            self.skipTest("Staged Moonshine v2 weights not found")

        from gigi.expression.speech import KittenTTSWrapper, TTS_MODEL, TTS_SAMPLE_RATE
        from gigi.perception.hearing import MoonshineTranscriber

        self.assertEqual(TTS_MODEL, "kitten")
        self.assertEqual(TTS_SAMPLE_RATE, 24000)

        tts = KittenTTSWrapper(model_dir=self.kitten_dir)
        wav24 = tts.synthesize("Hello Gigi, I brought a green dinosaur to play with.", voice="Bella")

        self.assertIsInstance(wav24, np.ndarray)
        self.assertEqual(wav24.dtype, np.float32)
        self.assertEqual(wav24.ndim, 1)
        self.assertGreater(wav24.size, 24000)  # > 1 second
        self.assertTrue(np.all(np.isfinite(wav24)))

        wav16 = signal.resample_poly(wav24, 2, 3).astype(np.float32)
        stt = MoonshineTranscriber(model_dir=self.moonshine_dir, arch="small_streaming")
        try:
            transcript = stt.transcribe(wav16, language="en")
        finally:
            stt.close()

        self.assertIsInstance(transcript, str)
        low = transcript.lower()
        self.assertIn("green", low, f"Expected 'green' in transcript: {transcript!r}")
        self.assertIn("dinosaur", low, f"Expected 'dinosaur' in transcript: {transcript!r}")


class TestConversationVLM(unittest.TestCase):
    """Tests for thinking-tag cleanup and unified multimodal VLM client."""

    def test_clean_response_strips_think_blocks(self) -> None:
        from gigi.core.conversation import clean_response

        self.assertEqual(
            clean_response("<think>Let me think carefully.</think>Assistant: Hi friend!"),
            "Hi friend!",
        )
        self.assertEqual(
            clean_response("Gigi: Hello!<think>unclosed trailing thought"),
            "Hello!",
        )
        self.assertEqual(
            clean_response("<think>Only internal reasoning here."),
            "That sounds really interesting — tell me more!",
        )

    def test_encode_frame_to_base64_resizes_and_encodes(self) -> None:
        import cv2
        from gigi.core.conversation import encode_frame_to_base64

        frame = np.full((960, 1280, 3), 128, dtype=np.uint8)
        b64 = encode_frame_to_base64(frame, max_dim=448, jpeg_quality=80)
        raw = base64.b64decode(b64)
        decoded = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(decoded)
        self.assertLessEqual(max(decoded.shape[:2]), 448)

    def test_get_vision_response_sends_multimodal_payload(self) -> None:
        from gigi.core.conversation import Conversation

        conv = Conversation()
        frame = np.zeros((120, 160, 3), dtype=np.uint8)

        captured: dict = {}

        def fake_call_npu(messages, model=None, raise_on_error=False):
            captured["messages"] = messages
            return "<think>Looks like a red car.</think>red car"

        with patch.object(conv, "_call_npu", side_effect=fake_call_npu):
            reply = conv.get_vision_response(frame, user_prompt="What is this toy?")

        self.assertEqual(reply, "red car")
        msgs = captured["messages"]
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["role"], "user")
        content = msgs[1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "image_url")
        self.assertTrue(content[0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(content[1]["type"], "text")
        self.assertEqual(content[1]["text"], "What is this toy?")


class TestStoryGameVLM(unittest.TestCase):
    """Tests confirming YOLO removal and VLM prop identification in story_game.py."""

    def test_no_legacy_models_in_core_modules(self) -> None:
        speech_src = (PROJECT_ROOT / "src" / "gigi" / "expression" / "speech.py").read_text(encoding="utf-8")
        hearing_src = (PROJECT_ROOT / "src" / "gigi" / "perception" / "hearing.py").read_text(encoding="utf-8")
        story_src = (PROJECT_ROOT / "src" / "gigi" / "activities" / "story_game" / "story_game.py").read_text(encoding="utf-8")

        for token in ("NixTTSInference", "NixTokenizerEN", "silero_tts", "torch.hub", "v3_es", "multi_v2"):
            self.assertNotIn(token, speech_src, f"Legacy TTS token {token!r} still in speech.py")
        for token in (
            "SenseVoiceRKNNTranscriber",
            "WhisperModel",
            "WhisperAudioProcessor",
            "KaldiRecognizer",
            "speech_recognition",
            "load_vosk_model",
        ):
            self.assertNotIn(token, hearing_src, f"Legacy STT token {token!r} still in hearing.py")
        for token in ("yolov", "yolo11", "prop_classes", "cv2.dnn", "download_model_if_needed"):
            self.assertNotIn(token, story_src.lower(), f"Legacy YOLO token {token!r} still in story_game.py")

    def test_no_yolo_references_in_story_game(self) -> None:
        src = (PROJECT_ROOT / "src" / "gigi" / "activities" / "story_game" / "story_game.py").read_text(
            encoding="utf-8"
        )
        low = src.lower()
        for forbidden in ("yolov", "yolo11", "prop_classes", "cv2.dnn", "download_model_if_needed"):
            self.assertNotIn(forbidden, low, f"Unexpected legacy YOLO token {forbidden!r} in story_game.py")

    def test_identify_prop_with_vlm_variants(self) -> None:
        from gigi.activities.story_game.story_game import identify_prop_with_vlm

        frame = np.zeros((64, 64, 3), dtype=np.uint8)

        class FakeConv:
            def __init__(self, reply: str) -> None:
                self.reply = reply

            def get_vision_response(self, frame, user_prompt, system_prompt=None):
                return self.reply

        self.assertEqual(identify_prop_with_vlm(FakeConv("a green dinosaur."), frame), "green dinosaur")
        self.assertEqual(identify_prop_with_vlm(FakeConv("The plush bunny!"), frame), "plush bunny")
        self.assertIsNone(identify_prop_with_vlm(FakeConv("NONE"), frame))
        self.assertIsNone(identify_prop_with_vlm(FakeConv("No object visible"), frame))
        self.assertIsNone(identify_prop_with_vlm(FakeConv("That was great, thank you."), frame))
        self.assertIsNone(identify_prop_with_vlm(FakeConv("teddy bear"), None))

    def test_capture_prop_frame_returns_latest_frame(self) -> None:
        from gigi.activities.story_game.story_game import capture_prop_frame

        expected = np.full((32, 32, 3), 200, dtype=np.uint8)

        class FakeVision:
            motion_score = 0.0
            motion_threshold = 6.0

            def get_latest_frame(self):
                return expected

        got = capture_prop_frame(FakeVision(), timeout=1.0, settle_delay=0.05)
        self.assertIsNotNone(got)
        np.testing.assert_array_equal(got, expected)


class TestVLMFlaskServer(unittest.TestCase):
    """Tests for Setup/rkllm_vlm_server/vlm_flask_server.py using a mocked bridge."""

    @classmethod
    def setUpClass(cls) -> None:
        mod_path = PROJECT_ROOT / "Setup" / "rkllm_vlm_server" / "vlm_flask_server.py"
        spec = importlib.util.spec_from_file_location("vlm_flask_server", mod_path)
        assert spec and spec.loader
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_flask_endpoints(self) -> None:
        calls: list[tuple[str, str, int | None]] = []

        class FakeBridge:
            def infer(self, system_prompt: str, user_prompt: str, image_bytes: bytes | None = None) -> str:
                calls.append((system_prompt, user_prompt, len(image_bytes) if image_bytes is not None else None))
                return "I see a toy rocket!" if image_bytes is not None else "Hello from RKLLM!"

        try:
            app = self.mod.create_app(FakeBridge(), model_name="qwen3.5-0.8b")
        except ImportError:
            self.skipTest("flask not installed")

        app.config["TESTING"] = True
        client = app.test_client()

        # /health
        res = client.get("/health")
        self.assertEqual(res.status_code, 200)
        hdata = res.get_json()
        self.assertEqual(hdata["status"], "ok")
        self.assertTrue(hdata["multimodal"])

        # /rkllm_chat text
        res_txt = client.post(
            "/rkllm_chat",
            json={
                "model": "qwen3.5-0.8b",
                "messages": [
                    {"role": "system", "content": "Be brief."},
                    {"role": "user", "content": "Hi Gigi"},
                ],
                "stream": False,
            },
        )
        self.assertEqual(res_txt.status_code, 200)
        self.assertEqual(res_txt.get_json()["choices"][0]["message"]["content"], "Hello from RKLLM!")
        self.assertIsNone(calls[-1][2])

        # /v1/chat/completions multimodal base64 image
        fake_jpeg = b"\xff\xd8\xff\xe0fakejpeg"
        b64 = base64.b64encode(fake_jpeg).decode("ascii")
        res_img = client.post(
            "/v1/chat/completions",
            json={
                "model": "qwen3.5-0.8b",
                "messages": [
                    {"role": "system", "content": "Identify toys."},
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                            {"type": "text", "text": "What is this?"},
                        ],
                    },
                ],
                "stream": False,
            },
        )
        self.assertEqual(res_img.status_code, 200)
        self.assertEqual(res_img.get_json()["choices"][0]["message"]["content"], "I see a toy rocket!")
        self.assertEqual(calls[-1][2], len(fake_jpeg))

        # SSE streaming response
        res_sse = client.post(
            "/rkllm_chat",
            json={
                "model": "qwen3.5-0.8b",
                "messages": [{"role": "user", "content": "Stream test"}],
                "stream": True,
            },
        )
        self.assertEqual(res_sse.status_code, 200)
        body = res_sse.get_data(as_text=True)
        self.assertIn("data: ", body)
        self.assertIn("data: [DONE]", body)
        first_line = next(line for line in body.splitlines() if line.startswith("data: ") and line != "data: [DONE]")
        chunk = json.loads(first_line[6:])
        self.assertEqual(chunk["choices"][0]["delta"]["content"], "Hello from RKLLM!")


if __name__ == "__main__":
    unittest.main(verbosity=2)
