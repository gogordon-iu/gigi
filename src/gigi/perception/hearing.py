"""Microphone capture, English Moonshine v2 ASR, and pronunciation routing for Gigi.

Uses **Moonshine v2** (``moonshine-voice``, English ``SMALL_STREAMING`` quantized
``.ort`` bundle staged under ``Resources/moonshine/en-small-streaming/``) with
WebRTC VAD gating and optional CitrinetGOP pronunciation scoring. All legacy
STT backends (SenseVoice, Faster-Whisper, Vosk, PocketSphinx/SpeechRecognition)
have been removed in v0.3.0.
"""

from __future__ import annotations

import math
import os
import queue
import re
import threading
import time
from typing import Any, Callable

import numpy as np

try:
    import sounddevice as sd
except ImportError:
    sd = None

try:
    import webrtcvad
except ImportError:
    webrtcvad = None

from gigi.core.config import RESOURCES_DIR, USE_NPU_PRONUNCIATION

# --- Audio and recognition configuration -------------------------------------

INPUT_SAMPLE_RATE = 48000
TARGET_SAMPLE_RATE = 16000
SILENCE_THRESHOLD = 0.02
SILENCE_DURATION = 3.5

STT_BACKEND = "moonshine"


# --- Shared audio & transcript helpers ---------------------------------------

def resample_audio(audio_data: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    """Convert a mono PCM array between sample rates using polyphase FIR filtering."""
    gcd = math.gcd(orig_sr, target_sr)
    if orig_sr <= 0 or target_sr <= 0:
        raise ValueError("Sample rates must be positive integers.")
    if orig_sr == target_sr:
        return audio_data
    if len(audio_data) == 0:
        return audio_data.astype(np.int16)

    up = target_sr // gcd
    down = orig_sr // gcd
    num_samples = int(len(audio_data) * target_sr / orig_sr)
    try:
        from scipy import signal

        try:
            resampled = signal.resample_poly(audio_data.astype(np.float64), up, down)
        except Exception:
            if num_samples == 0:
                return np.empty(0, dtype=np.int16)
            resampled = signal.resample(audio_data, num_samples)
        return np.clip(np.nan_to_num(resampled, nan=0.0), -32768, 32767).astype(np.int16)
    except Exception:
        if num_samples == 0:
            return np.empty(0, dtype=np.int16)
        indices = np.linspace(0, len(audio_data) - 1, num_samples)
        resampled = np.interp(indices, np.arange(len(audio_data)), audio_data)
        return np.clip(np.nan_to_num(resampled, nan=0.0), -32768, 32767).astype(np.int16)


def clean_transcript(text: str) -> str:
    """Remove known non-speech markers and collapse whitespace."""
    if not text:
        return ""
    text = " ".join(text.split())
    for artifact in ("[BLANK_AUDIO]", "[MUSIC]", "[NOISE]", "♪", "♫"):
        text = text.replace(artifact, "")
    return text.strip()


# --- Moonshine v2 English STT Engine -----------------------------------------

class MoonshineTranscriber:
    """Offline English streaming-architecture STT via Moonshine v2 ONNX."""

    def __init__(
        self,
        model_dir: str | os.PathLike[str] | None = None,
        arch: str | None = None,
    ) -> None:
        from moonshine_voice import ModelArch, get_model_for_language
        from moonshine_voice.transcriber import Transcriber

        arch_name = (
            arch or os.environ.get("GIGI_MOONSHINE_ARCH", "small_streaming")
        ).strip().lower()
        arch_map = {
            "tiny": ModelArch.TINY,
            "base": ModelArch.BASE,
            "tiny_streaming": ModelArch.TINY_STREAMING,
            "base_streaming": ModelArch.BASE_STREAMING,
            "small_streaming": ModelArch.SMALL_STREAMING,
            "medium_streaming": ModelArch.MEDIUM_STREAMING,
        }
        self.model_arch = arch_map.get(arch_name, ModelArch.SMALL_STREAMING)

        resolved_dir: str | None = None
        env_dir = (
            str(model_dir)
            if model_dir is not None
            else os.environ.get("GIGI_MOONSHINE_MODEL_DIR")
        )
        if env_dir and os.path.isdir(env_dir):
            resolved_dir = env_dir
        else:
            default_subdir = (
                "en-tiny-streaming"
                if self.model_arch == ModelArch.TINY_STREAMING
                else "en-small-streaming"
            )
            staged_dir = RESOURCES_DIR / "moonshine" / default_subdir
            if staged_dir.is_dir():
                resolved_dir = str(staged_dir)

        if resolved_dir is not None:
            self.model_path = resolved_dir
        else:
            cache_root = RESOURCES_DIR / "moonshine" / "cache"
            cache_root.mkdir(parents=True, exist_ok=True)
            self.model_path, self.model_arch = get_model_for_language(
                "en", self.model_arch, cache_root=cache_root
            )

        self.transcriber = Transcriber(
            model_path=self.model_path,
            model_arch=self.model_arch,
        )
        print(
            f"[Hearing] Moonshine v2 ({self.model_arch.name}) loaded from {self.model_path}"
        )

    def transcribe(self, audio_float: np.ndarray, language: str = "en") -> str:
        """Transcribe normalized mono 16 kHz float32 English audio."""
        if self.transcriber is None:
            return ""
        try:
            audio = np.asarray(audio_float, dtype=np.float32).flatten()
            if audio.size == 0:
                return ""
            audio = np.clip(np.nan_to_num(audio, nan=0.0), -1.0, 1.0)
            transcript = self.transcriber.transcribe_without_streaming(
                audio.tolist(), sample_rate=TARGET_SAMPLE_RATE
            )
            lines = [
                line.text.strip()
                for line in getattr(transcript, "lines", [])
                if getattr(line, "text", "").strip()
            ]
            return clean_transcript(" ".join(lines))
        except Exception as exc:
            print(f"[Hearing] Moonshine transcription error: {exc}")
            return ""

    def close(self) -> None:
        if getattr(self, "transcriber", None) is not None:
            try:
                self.transcriber.close()
            except Exception:
                pass
            self.transcriber = None

    def release(self) -> None:
        self.close()


# --- Hearing controller ------------------------------------------------------

class Hearing:
    """Coordinate microphone capture, WebRTC VAD, Moonshine v2 STT, and feedback."""

    def __init__(self, languages: str | list[str] = "en", verbose: bool = False) -> None:
        print("Initializing hearing (Moonshine v2, English) ...")
        self.verbose = verbose
        self.words: str | None = None
        self.texts: list[str] = []
        self.mic_index = self.get_usb_microphone()
        self.raw_audio_buffer: list[np.ndarray] = []

        # Pronunciation scoring hook (CitrinetGOP lazy-loaded only when requested)
        self.pronunciation_mode = False
        self.pronunciation_grammar: list[str] = []
        self.citrinet_gop: Any = None
        self.use_citrinet_gop = USE_NPU_PRONUNCIATION
        self.pronunciation_engine = "moonshine"

        self.silence_duration = SILENCE_DURATION
        self.stream_lock = threading.Lock()

        self.model = MoonshineTranscriber()
        self.use_moonshine = True
        self.vad = webrtcvad.Vad(2) if webrtcvad is not None else None
        self.vad_frame_duration = 30
        self.vad_frame_size = int(TARGET_SAMPLE_RATE * self.vad_frame_duration / 1000)
        self.speech_threshold = 0.10
        self.last_vad_speech_time: float | None = None
        self.last_segment_words: list[str] = []
        self.audio_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=5)
        self._raw_buffer: list[np.ndarray] = []
        self._raw_buf_duration = 2.0

    def load_citrinet_gop(self) -> None:
        """Lazily initialize the optional CitrinetGOP pronunciation assessor."""
        if self.citrinet_gop is None:
            try:
                from gigi.perception.pronunciation import CitrinetGOP

                self.citrinet_gop = CitrinetGOP()
            except Exception as exc:
                print(f"[Hearing] Failed to load CitrinetGOP: {exc}")

    # --- Microphone discovery & VAD ------------------------------------------

    def get_usb_microphone(self) -> int | None:
        """Find the first sounddevice input containing ``USB``, else None."""
        if sd is None:
            return None
        devices = sd.query_devices()
        usb_devices = [
            i
            for i, device in enumerate(devices)
            if device["max_input_channels"] > 0 and "USB" in device["name"]
        ]
        return usb_devices[0] if usb_devices else None

    def _open_input_stream(self, callback: Callable[..., None]) -> Any | None:
        """Open a mono int16 sounddevice InputStream, retrying with default device."""
        if sd is None:
            return None
        time.sleep(0.15)
        with self.stream_lock:
            stream = None
            try:
                stream = sd.InputStream(
                    samplerate=INPUT_SAMPLE_RATE,
                    channels=1,
                    device=self.mic_index,
                    callback=callback,
                    blocksize=8192,
                    dtype="int16",
                )
            except Exception as exc:
                print(f"[Hearing] Failed to open InputStream (mic={self.mic_index}): {exc}")
                if self.mic_index is not None:
                    try:
                        stream = sd.InputStream(
                            samplerate=INPUT_SAMPLE_RATE,
                            channels=1,
                            device=None,
                            callback=callback,
                            blocksize=8192,
                            dtype="int16",
                        )
                    except Exception as exc2:
                        print(f"[Hearing] Failed to open default InputStream: {exc2}")
            return stream

    def contains_speech(self, audio_data: np.ndarray) -> bool:
        """Return True when enough 30 ms frames contain speech according to WebRTC VAD."""
        if self.vad is None:
            amplitudes = np.abs(audio_data.astype(np.float64))
            return bool(np.any(np.isfinite(amplitudes) & (amplitudes > 500)))

        audio_bytes = audio_data.astype(np.int16).tobytes()
        speech_frames = 0
        total_frames = 0
        step = self.vad_frame_size * 2

        for i in range(0, len(audio_bytes), step):
            frame = audio_bytes[i : i + step]
            if len(frame) < step:
                continue
            try:
                if self.vad.is_speech(frame, TARGET_SAMPLE_RATE):
                    speech_frames += 1
                total_frames += 1
            except Exception:
                continue

        if total_frames == 0:
            return False
        return (speech_frames / total_frames) >= self.speech_threshold

    # --- Recognition cleanup & deduplication ---------------------------------

    def remove_duplicate_words(self, current_words: list[str]) -> list[str]:
        """Remove tag tokens and longest suffix/prefix overlap with the previous chunk."""
        if not current_words:
            return []
        filtered = [
            w
            for w in current_words
            if w
            and w.lower() not in ("[unk]", "unk", "<unk>")
            and not re.match(r"^<.*?>$", w)
        ]
        if not filtered:
            return []

        if self.last_segment_words:
            overlap = 0
            limit = min(len(self.last_segment_words), len(filtered))
            for i in range(1, limit + 1):
                if self.last_segment_words[-i:] == filtered[:i]:
                    overlap = i
            unique = filtered[overlap:]
        else:
            unique = filtered

        self.last_segment_words = filtered[-10:]
        return unique

    def _is_hallucination(self, text: str) -> bool:
        """Detect repeated 4-word phrases characteristic of ASR looping."""
        words = text.strip().split()
        if len(words) < 6:
            return False
        for i in range(len(words) - 3):
            chunk = " ".join(words[i : i + 4])
            if text.count(chunk) > 2:
                return True
        return False

    def transcribe_with_dedup(
        self, audio_float: np.ndarray, language: str = "en"
    ) -> str:
        """Transcribe a 16 kHz mono float32 chunk with Moonshine v2 and dedup guards."""
        min_samples = 4800 if getattr(self, "pronunciation_mode", False) else 8000
        if len(audio_float) < min_samples:
            return ""

        if (
            getattr(self, "pronunciation_mode", False)
            and getattr(self, "pronunciation_engine", "moonshine") == "citrinet"
            and getattr(self, "use_citrinet_gop", True)
        ):
            self.load_citrinet_gop()

        try:
            result = self.model.transcribe(audio_float, language=language)
            if not result:
                return ""
            unique_words = self.remove_duplicate_words(result.strip().split())
            if not unique_words:
                return ""
            cleaned = " ".join(unique_words)
            if self._is_hallucination(cleaned):
                if self.verbose:
                    print("[Moonshine] Hallucination detected, discarding.")
                return ""
            return cleaned
        except Exception as exc:
            if self.verbose:
                print(f"[Moonshine] Transcription error: {exc}")
            return ""

    # --- Audio callback & buffer utilities -----------------------------------

    def audio_callback_optimized(
        self,
        indata: np.ndarray,
        frames: int,
        time_info: Any,
        status: Any,
    ) -> None:
        """Buffer 48 kHz PCM, resample to 16 kHz, and enqueue VAD-approved chunks."""
        audio_data = indata.flatten().copy()
        if len(audio_data) == 0:
            return

        audio_float = audio_data.astype(np.float32) / 32768.0
        self._raw_buffer.append(audio_float)

        total_samples = sum(len(c) for c in self._raw_buffer)
        if total_samples >= int(INPUT_SAMPLE_RATE * self._raw_buf_duration):
            chunk_native = np.concatenate(self._raw_buffer)
            self._raw_buffer = []

            pcm_native = np.clip(
                np.nan_to_num(chunk_native * 32768.0, nan=0.0), -32768, 32767
            ).astype(np.int16)
            pcm_16k = resample_audio(pcm_native, INPUT_SAMPLE_RATE, TARGET_SAMPLE_RATE)
            float_16k = pcm_16k.astype(np.float32) / 32768.0

            if self.contains_speech(pcm_16k):
                self.last_vad_speech_time = time.time()
                try:
                    self.audio_queue.put_nowait(float_16k)
                except queue.Full:
                    try:
                        self.audio_queue.get_nowait()
                        self.audio_queue.put_nowait(float_16k)
                    except (queue.Empty, queue.Full):
                        pass

    def is_silent(self, audio: np.ndarray) -> bool | np.bool_:
        return np.abs(audio).mean() < SILENCE_THRESHOLD

    def check_audio_levels(self, audio_chunk: np.ndarray) -> float | np.floating:
        return np.abs(audio_chunk).mean()

    def get_full_audio(self) -> np.ndarray | None:
        if self.raw_audio_buffer:
            return np.concatenate(self.raw_audio_buffer)
        return None

    def clear_audio_buffer(self) -> None:
        self.raw_audio_buffer = []
        self._raw_buffer = []

    # --- Listening loops & threaded wrappers ---------------------------------

    def listen(self, stop_event: threading.Event | None = None) -> None:
        """Capture and transcribe speech until silence follows speech or stopped."""
        if getattr(self, "face", None):
            self.face.feedback_state = "listening"

        self.audio_queue = queue.Queue()
        self.last_vad_speech_time = None
        text = ""
        self.last_segment_words = []

        stream = self._open_input_stream(self.audio_callback_optimized)
        if stream is None:
            print("[Hearing] Failed to initialize microphone. Exiting listen.")
            if getattr(self, "face", None):
                self.face.feedback_state = None
            return

        with stream:
            print("Listening (Moonshine v2)... Speak into the microphone.")
            while True:
                if stop_event and stop_event.is_set():
                    break
                try:
                    audio_float = self.audio_queue.get(timeout=0.3)
                except queue.Empty:
                    if (
                        self.last_vad_speech_time is not None
                        and len(text.split()) >= 1
                        and (time.time() - self.last_vad_speech_time) > self.silence_duration
                    ):
                        print("Silence detected. Stopping transcription.")
                        break
                    continue

                self.raw_audio_buffer.append(audio_float)
                transcription = self.transcribe_with_dedup(audio_float, language="en")
                if transcription:
                    print(f"Transcription: {transcription}")
                    text += transcription + " "

            if text.strip():
                self.texts.append(text.strip())
            if stop_event is not None:
                stop_event.set()

        if getattr(self, "face", None):
            self.face.feedback_state = None

    def listen_fluid(
        self,
        stop_event: threading.Event | None = None,
        check_callback: Callable[[str], bool] | None = None,
        n_transcripts: int = 1,
        silence_duration: float = 5.0,
    ) -> None:
        """Listen with periodic callback checks and pure-silence timeout."""
        prev_silence = self.silence_duration
        prev_buf_dur = self._raw_buf_duration
        try:
            self.silence_duration = silence_duration
            if getattr(self, "pronunciation_mode", False):
                self._raw_buf_duration = 0.4

            if getattr(self, "face", None):
                self.face.feedback_state = "listening"
                if hasattr(self.face, "set_reading_status"):
                    self.face.set_reading_status("listening")

            self.audio_queue = queue.Queue()
            self.last_vad_speech_time = None
            start_time = time.time()
            text = ""
            chunk_count = 0
            self.last_segment_words = []

            stream = self._open_input_stream(self.audio_callback_optimized)
            if stream is None:
                print("[Hearing] Failed to initialize microphone. Exiting listen_fluid.")
                return

            with stream:
                print(f"Fluid Listening (silence_duration={self.silence_duration}s)...")
                while True:
                    if stop_event and stop_event.is_set():
                        break
                    try:
                        if getattr(self, "face", None) and hasattr(self.face, "set_reading_status"):
                            self.face.set_reading_status("listening")
                        audio_float = self.audio_queue.get(timeout=0.5)
                    except queue.Empty:
                        ref_time = (
                            self.last_vad_speech_time
                            if self.last_vad_speech_time is not None
                            else start_time
                        )
                        if (time.time() - ref_time) > self.silence_duration:
                            print("Silence timeout reached. Stopping transcription.")
                            break
                        continue

                    if getattr(self, "face", None) and hasattr(self.face, "set_reading_status"):
                        self.face.set_reading_status("transcribing")
                    self.raw_audio_buffer.append(audio_float)
                    transcription = self.transcribe_with_dedup(audio_float, language="en")
                    if transcription:
                        print(f"Transcription: {transcription}")
                        text += transcription + " "
                        chunk_count += 1
                        if check_callback and chunk_count >= n_transcripts:
                            if check_callback(text.strip()):
                                if stop_event is not None:
                                    stop_event.set()
                                break
                            chunk_count = 0

                if text.strip():
                    self.texts.append(text.strip())
                if stop_event is not None:
                    stop_event.set()

            if getattr(self, "face", None):
                self.face.feedback_state = None
                if hasattr(self.face, "set_reading_status"):
                    self.face.set_reading_status("idle")
        finally:
            self.silence_duration = prev_silence
            self._raw_buf_duration = prev_buf_dur

    def hearing_thread(
        self, stop_event: threading.Event | None = None
    ) -> threading.Thread:
        if stop_event is None:
            stop_event = threading.Event()

        def safe_listen(*args: Any, **kwargs: Any) -> None:
            try:
                self.listen(*args, **kwargs)
            except Exception as exc:
                print(f"[Hearing] Critical exception in listen thread: {exc}")
                import traceback

                traceback.print_exc()
                if getattr(self, "face", None):
                    self.face.feedback_state = None
                    if hasattr(self.face, "set_reading_status"):
                        self.face.set_reading_status("idle")

        return threading.Thread(target=safe_listen, args=[stop_event])

    def hearing_fluid_thread(
        self,
        stop_event: threading.Event | None = None,
        check_callback: Callable[[str], bool] | None = None,
        n_transcripts: int = 1,
        silence_duration: float = 5.0,
    ) -> threading.Thread:
        if stop_event is None:
            stop_event = threading.Event()

        def safe_listen_fluid(*args: Any, **kwargs: Any) -> None:
            try:
                self.listen_fluid(*args, **kwargs)
            except Exception as exc:
                print(f"[Hearing] Critical exception in listen_fluid thread: {exc}")
                import traceback

                traceback.print_exc()
                if getattr(self, "face", None):
                    self.face.feedback_state = None
                    if hasattr(self.face, "set_reading_status"):
                        self.face.set_reading_status("idle")

        return threading.Thread(
            target=safe_listen_fluid,
            args=[stop_event, check_callback, n_transcripts, silence_duration],
        )

    def run_hearing(self) -> None:
        self.clear_audio_buffer()
        t = self.hearing_thread()
        t.start()
        t.join()

    def close(self) -> None:
        if getattr(self, "model", None) is not None and hasattr(self.model, "close"):
            self.model.close()


if __name__ == "__main__":
    hearing = Hearing(verbose=True)
    try:
        hearing.run_hearing()
        print(hearing.texts)
    finally:
        hearing.close()
