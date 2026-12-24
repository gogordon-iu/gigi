"""Speech synthesis, audio caching, and synchronized playback for the Gigi robot.

Uses **KittenTTS** (``kitten-tts-nano-0.8-int8``) offline via ONNX Runtime
(24 kHz mono English) with bundled eSpeak-NG phonemization (``espeakng_loader``).
No PyTorch, Nix-TTS, Silero, or multilingual models are used.
"""

from __future__ import annotations

# --- Optional FFmpeg integration ---------------------------------------------

IS_FFMPEG = False
try:
    import ffmpeg

    IS_FFMPEG = True
except Exception:
    IS_FFMPEG = False

# --- Standard library and numerical dependencies -----------------------------

import logging
import math
import numpy as np

import os
import time as sleep_time
import threading
import json
import time
import shutil
import sys
import platform
import uuid
from typing import Any

from gigi.core.config import IS_ROBOT, ASSETS_DIR


# --- Audio resampling --------------------------------------------------------

def resample_linear(
    y: Any, orig_sr: float, target_sr: float
) -> np.ndarray:
    """Resample real-valued audio, preferring polyphase FIR filtering.

    Despite its historical name, this function first attempts
    ``scipy.signal.resample_poly`` (BUG-261009-08). For integer sample rates,
    the rates are reduced by their greatest common divisor to obtain exact
    integer up/down factors. SciPy applies a low-pass FIR filter as part of
    the polyphase conversion, reducing aliasing compared with interpolation.

    If SciPy cannot be imported, rates are nonintegral, or polyphase conversion
    fails, the original linear-interpolation implementation is used. Its
    output length is truncated to ``int(length / orig_sr * target_sr)``,
    whereas SciPy may round the output length upward.

    Two-dimensional input is interpreted using the longer dimension as the
    sample axis; ties use axis zero. This supports common channel-first and
    sample-first layouts, but ambiguous short recordings should be converted
    to mono by the caller before resampling.

    Args:
        y: One-dimensional samples or a two-dimensional real numeric array.
        orig_sr: Finite, positive input sample rate in Hz.
        target_sr: Finite, positive desired sample rate in Hz.

    Returns:
        Resampled audio with the original dimensional layout. Equal-rate or
        empty input is returned after conversion with ``np.asarray``.
        Polyphase results and two-dimensional fallback results retain the
        input dtype; the one-dimensional interpolation fallback returns
        NumPy's floating-point interpolation result.

    Raises:
        TypeError: If samples are nonnumeric or complex.
        ValueError: If the array dimensionality or either sample rate is
            invalid.
        MemoryError: If the requested output cannot be allocated.

    Example:
        >>> audio = np.zeros(22050, dtype=np.float32)
        >>> converted = resample_linear(audio, 22050, 48000)
        >>> converted.shape
        (48000,)
    """
    y = np.asarray(y)
    if y.ndim not in (1, 2):
        raise ValueError("Audio data must be one- or two-dimensional.")
    if not np.issubdtype(y.dtype, np.number) or np.iscomplexobj(y):
        raise TypeError("Audio data must contain real numeric samples.")
    try:
        orig_sr = float(orig_sr)
        target_sr = float(target_sr)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Sample rates must be finite positive numbers.") from exc
    if not (
        math.isfinite(orig_sr) and orig_sr > 0
        and math.isfinite(target_sr) and target_sr > 0
    ):
        raise ValueError("Sample rates must be finite positive numbers.")

    if orig_sr == target_sr or y.size == 0:
        return y

    try:
        from scipy import signal

        # Reducing by GCD avoids unnecessarily large polyphase filter factors.
        if not orig_sr.is_integer() or not target_sr.is_integer():
            raise ValueError("Polyphase conversion requires integer sample rates.")
        divisor = math.gcd(int(orig_sr), int(target_sr))
        up = int(target_sr) // divisor
        down = int(orig_sr) // divisor
        axis = 0 if y.ndim > 1 and y.shape[0] >= y.shape[1] else -1

        # Filtering integer arrays directly can lose precision inside SciPy.
        samples = y.astype(np.float64) if np.issubdtype(y.dtype, np.integer) else y
        return signal.resample_poly(samples, up, down, axis=axis).astype(y.dtype)
    except Exception:
        # Preserve the legacy fallback if SciPy or polyphase conversion fails.
        # Endpoint-inclusive grids deliberately retain its existing behavior.
        if y.ndim == 1:
            duration = len(y) / orig_sr
            num_samples = int(duration * target_sr)
            old_x = np.linspace(0, duration, len(y))
            new_x = np.linspace(0, duration, num_samples)
            return np.interp(new_x, old_x, y)
        else:
            if y.shape[0] < y.shape[1]:
                channels = y.shape[0]
                length = y.shape[1]
                duration = length / orig_sr
                num_samples = int(duration * target_sr)
                old_x = np.linspace(0, duration, length)
                new_x = np.linspace(0, duration, num_samples)
                resampled = np.zeros((channels, num_samples), dtype=y.dtype)
                for i in range(channels):
                    resampled[i] = np.interp(new_x, old_x, y[i])
                return resampled
            else:
                length = y.shape[0]
                channels = y.shape[1]
                duration = length / orig_sr
                num_samples = int(duration * target_sr)
                old_x = np.linspace(0, duration, length)
                new_x = np.linspace(0, duration, num_samples)
                resampled = np.zeros((num_samples, channels), dtype=y.dtype)
                for i in range(channels):
                    resampled[:, i] = np.interp(new_x, old_x, y[:, i])
                return resampled


# --- Asset paths and recording names -----------------------------------------

base_assets_path = str(ASSETS_DIR) + "/"
AUDIO_DELAY = 1.0
recorded_speech_path = str(ASSETS_DIR / "recorded_speech") + "/"
recorded_speech_filename = str(ASSETS_DIR / "recorded_speech" / "recorded.json")
audio_path = str(ASSETS_DIR / "audio") + "/"


def generate_random_filename(extension: str = "txt") -> str:
    """Generate a UUID-based filename without creating a file.

    Args:
        extension: Filename extension without the leading dot.

    Returns:
        A hexadecimal UUID followed by a dot and the supplied extension.

    Example:
        >>> name = generate_random_filename("wav")
        >>> name.endswith(".wav")
        True
    """
    return f"{uuid.uuid4().hex}.{extension}"


# --- Audio backend configuration ---------------------------------------------

SOUND_OPTION = "pygame"   # "pygame" | "sounddevice"

import soundfile as sf

def _select_default_alsa_device() -> str:
    """Select the active Orange Pi ALSA output device based on connected display/audio hardware."""
    try:
        if os.path.exists("/etc/asound.conf"):
            with open("/etc/asound.conf", "r", encoding="utf-8", errors="ignore") as f:
                if "pcm.gigi_out" in f.read():
                    return "gigi_out"
    except OSError:
        pass
    try:
        if os.path.exists("/sys/class/drm/card0-DP-1/status"):
            with open("/sys/class/drm/card0-DP-1/status", "r", encoding="utf-8") as f:
                if f.read().strip() == "connected":
                    return "hw:1,0"
        if os.path.exists("/sys/class/drm/card0-HDMI-A-1/status"):
            with open("/sys/class/drm/card0-HDMI-A-1/status", "r", encoding="utf-8") as f:
                if f.read().strip() == "connected":
                    return "hw:0,0"
    except OSError:
        pass
    return "hw:0,0"


if SOUND_OPTION == "pygame":
    # SDL reads device settings during import/initialization. Respect explicit
    # deployment overrides rather than replacing a user's selected device.
    if platform.system() != "Windows":
        if "SDL_AUDIODRIVER" not in os.environ:
            os.environ["SDL_AUDIODRIVER"] = "alsa"
        if "AUDIODEV" not in os.environ:
            os.environ["AUDIODEV"] = _select_default_alsa_device()

    os.environ['PYGAME_HIDE_SUPPORT_PROMPT'] = "1"
    try:
        import pygame
        from pygame import mixer
        from pygame import time as pygame_time   # Keep Python sleep separate.
    except ImportError:
        pygame = None
        mixer = None
        pygame_time = None

elif SOUND_OPTION == "sounddevice":
    import sounddevice as sd


# --- TTS backend configuration -----------------------------------------------

class KittenTTSWrapper:
    """Self-contained offline KittenTTS ONNX wrapper (24 kHz, English-only).

    Runs directly on ``onnxruntime`` + ``phonemizer`` + ``espeakng_loader``
    without pulling heavy optional packages (``torch``, ``spacy``, ``misaki``)
    and without making runtime Hugging Face network calls.
    """

    SAMPLE_RATE: int = 24000

    # Exact symbol layout matching KittenTTS 0.8 ONNX embedding table indices
    # (note duplicate quote/apostrophe entries preserve trained IDs: '"'->15, "'"->176).
    _SYMBOLS: str = (
        '$;:,.!?\xa1\xbf\u2014\u2026"\xab\xbb"" '
        'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
        '\u0251\u0250\u0252\xe6\u0253\u0299\u03b2\u0254\u0255\xe7\u0257\u0256'
        '\xf0\u02a4\u0259\u0258\u025a\u025b\u025c\u025d\u025e\u025f\u0284\u0261'
        '\u0260\u0262\u029b\u0266\u0267\u0127\u0265\u029c\u0268\u026a\u029d\u026d'
        '\u026c\u026b\u026e\u029f\u0271\u026f\u0270\u014b\u0273\u0272\u0274\xf8'
        '\u0275\u0278\u03b8\u0153\u0276\u0298\u0279\u027a\u027e\u027b\u0280\u0281'
        '\u027d\u0282\u0283\u0288\u02a7\u0289\u028a\u028b\u2c71\u028c\u0263\u0264'
        '\u028d\u03c7\u028e\u028f\u0291\u0290\u0292\u0294\u02a1\u0295\u02a2\u01c0'
        '\u01c1\u01c2\u01c3\u02c8\u02cc\u02d0\u02d1\u02bc\u02b4\u02b0\u02b1\u02b2'
        '\u02b7\u02e0\u02e4\u02de\u2193\u2191\u2192\u2197\u2198\'\u0329\'\u1d7b'
    )

    def __init__(
        self,
        model_dir: str | os.PathLike[str] | None = None,
        intra_op_threads: int | None = None,
    ) -> None:
        import re as _re
        import onnxruntime as ort
        import espeakng_loader
        from phonemizer.backend import EspeakBackend
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
        from gigi.core.config import RESOURCES_DIR

        self._re = _re
        if model_dir is None:
            env_dir = os.environ.get("GIGI_KITTENTTS_DIR")
            model_dir = env_dir if env_dir else (RESOURCES_DIR / "kittentts" / "kitten-tts-nano-0.8-int8")
        self.model_dir = str(model_dir)

        cfg_path = os.path.join(self.model_dir, "config.json")
        if not os.path.isfile(cfg_path):
            raise FileNotFoundError(f"KittenTTS config.json not found in {self.model_dir}")

        with open(cfg_path, "r", encoding="utf-8") as f:
            self.config = json.load(f)

        model_path = os.path.join(self.model_dir, self.config["model_file"])
        voices_path = os.path.join(self.model_dir, self.config["voices"])
        if not os.path.isfile(model_path) or not os.path.isfile(voices_path):
            raise FileNotFoundError(f"KittenTTS weights missing in {self.model_dir}")

        self.voices = np.load(voices_path)
        self.voice_aliases: dict[str, str] = dict(self.config.get("voice_aliases", {}))
        self.speed_priors: dict[str, float] = dict(self.config.get("speed_priors", {}))
        self.available_voices: list[str] = list(self.voices.files)
        self.word_index: dict[str, int] = {ch: idx for idx, ch in enumerate(self._SYMBOLS)}

        # Configure bundled eSpeak-NG shared library & data for offline phonemization.
        EspeakWrapper.set_library(espeakng_loader.get_library_path())
        data_path = espeakng_loader.get_data_path()
        os.environ["ESPEAK_DATA_PATH"] = data_path
        if hasattr(EspeakWrapper, "set_data_path"):
            EspeakWrapper.set_data_path(data_path)

        self.phonemizer = EspeakBackend(
            language="en-us", preserve_punctuation=True, with_stress=True
        )

        # Pin to the 4 Cortex-A76 performance cores on Orange Pi 5 Pro (RK3588).
        sess_opts = ort.SessionOptions()
        threads = intra_op_threads if intra_op_threads is not None else (4 if IS_ROBOT else 0)
        if threads > 0:
            sess_opts.intra_op_num_threads = int(threads)
            sess_opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            model_path, sess_options=sess_opts, providers=["CPUExecutionProvider"]
        )

    def _chunk_text(self, text: str, max_len: int = 400) -> list[str]:
        def _ensure_punct(s: str) -> str:
            s = s.strip()
            if not s:
                return s
            return s if s[-1] in ".!?,;:" else (s + ",")

        chunks: list[str] = []
        for sentence in self._re.split(r"[.!?]+", text):
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(sentence) <= max_len:
                chunks.append(_ensure_punct(sentence))
            else:
                temp = ""
                for word in sentence.split():
                    if len(temp) + len(word) + 1 <= max_len:
                        temp = f"{temp} {word}" if temp else word
                    else:
                        if temp:
                            chunks.append(_ensure_punct(temp))
                        temp = word
                if temp:
                    chunks.append(_ensure_punct(temp))
        return chunks

    def _synthesize_chunk(self, text: str, voice_key: str, speed: float) -> np.ndarray:
        phonemes_list = self.phonemizer.phonemize([text])
        phonemes = " ".join(self._re.findall(r"\w+|[^\w\s]", phonemes_list[0]))
        tokens = [self.word_index[c] for c in phonemes if c in self.word_index]
        tokens = [0] + tokens + [10, 0]

        voice_bank = self.voices[voice_key]
        ref_id = min(len(text), voice_bank.shape[0] - 1)
        ref_s = voice_bank[ref_id:ref_id + 1]

        outputs = self.session.run(
            None,
            {
                "input_ids": np.array([tokens], dtype=np.int64),
                "style": ref_s,
                "speed": np.array([speed], dtype=np.float32),
            },
        )
        audio = np.asarray(outputs[0], dtype=np.float32).flatten()
        # Trim the trailing padding emitted by the StyleTTS2/ISTFTNet ONNX graph.
        if audio.size > 5000:
            audio = audio[:-5000]
        return audio

    def synthesize(self, text: str, voice: str = "Bella", speed: float = 1.0) -> np.ndarray:
        """Synthesize English text into a 1D float32 mono waveform at 24 kHz."""
        if not text or not str(text).strip():
            return np.zeros(0, dtype=np.float32)

        voice_key = self.voice_aliases.get(voice, voice)
        if voice_key not in self.available_voices:
            voice_key = self.voice_aliases.get("Bella", self.available_voices[0])

        effective_speed = float(speed) * float(self.speed_priors.get(voice_key, 1.0))
        chunks = self._chunk_text(str(text))
        if not chunks:
            return np.zeros(0, dtype=np.float32)

        parts = [self._synthesize_chunk(chunk, voice_key, effective_speed) for chunk in chunks]
        return np.concatenate(parts, axis=-1).astype(np.float32)


def _kittentts_ready() -> bool:
    """Return True if local KittenTTS weights and minimal runtime deps exist."""
    try:
        import onnxruntime  # noqa: F401
        import espeakng_loader  # noqa: F401
        from phonemizer.backend import EspeakBackend  # noqa: F401
        from gigi.core.config import RESOURCES_DIR

        env_dir = os.environ.get("GIGI_KITTENTTS_DIR")
        model_dir = env_dir if env_dir else str(RESOURCES_DIR / "kittentts" / "kitten-tts-nano-0.8-int8")
        return (
            os.path.isfile(os.path.join(model_dir, "config.json"))
            and os.path.isfile(os.path.join(model_dir, "voices.npz"))
        )
    except Exception:
        return False


# English-only KittenTTS configuration (24 kHz ONNX, zero PyTorch).
TTS_MODEL = "kitten"
TTS_SAMPLE_RATE = KittenTTSWrapper.SAMPLE_RATE

# Preserve this public mapping's historical spelling for external callers.
lanugage_speakers = {
    'en': (
        'kitten_nano_0.8_int8',
        {'female': os.environ.get("GIGI_TTS_VOICE", "Bella"), 'male': 'Jasper'},
        TTS_SAMPLE_RATE,
    ),
}


# --- Speech service ----------------------------------------------------------

class Speech:
    """Manage TTS models, activity-specific recordings, and audio playback.

    Text can be synthesized on demand or reused from an activity's persistent
    recording index. Loaded sounds and normalized amplitude envelopes are
    cached in ``audio_objects``. The cache entry schema depends on the backend:
    pygame entries contain ``sound`` and ``envelope``; sounddevice entries
    contain ``data``, ``samplerate``, and ``envelope``.

    Args:
        languages: Retained compatibility argument (English-only KittenTTS is
            always used).
        activity: Optional activity name used to select the recording folder.
        child: Whether ``save_audio_file`` should attempt child-voice pitch
            conversion with FFmpeg.
        gender: Preferred speaker gender where the language provides choices.
        verbose: Whether to print additional audio-file diagnostics.

    Attributes:
        sample_rate: Envelope window duration in seconds, not an audio rate.
        speaker_sample_rate: Rate used when writing playback-ready audio.
        device_samplerate: Selected output device's playback rate.
        wav_sr: Configured synthesis sample rate.
        keep_record: Whether generated assets are persisted and indexed.
        recorded_audio: Activity-to-recording mappings loaded from JSON.
        audio_objects: In-memory backend-specific playback entries.

    Example:
        With the selected dependencies and audio device installed::

            speech = Speech(languages="en", activity="greeting")
            worker = speech.audio_thread(text="Hello!")
            worker.start()
            worker.join()

    Notes:
        Threads returned by the helper methods are not started automatically.
        Reconfiguration and recording-index writes should be coordinated by
        the caller when using one instance from multiple threads.
    """

    # --- Initialization and device setup -------------------------------------

    def __init__(
        self,
        languages: str | list[str] = "en",
        activity: str | None = None,
        child: bool = False,
        gender: str = 'female',
        verbose: bool = False,
    ) -> None:
        """Initialize recording state, playback hardware, and TTS models.

        Args:
            languages: One language key or a list of language keys.
            activity: Initial activity name; ``None`` uses shared recordings.
            child: Enable optional pitch processing when saving audio.
            gender: Speaker preference for gender-indexed voice selections.
            verbose: Enable additional diagnostic output.

        Returns:
            None.

        Raises:
            OSError: If asset directories or the recording index cannot be
                created.
            RuntimeError: If pygame is available but cannot initialize a
                usable mixer.
            KeyError: If a requested language is not configured.
            Exception: If the selected model or device backend fails to load.

        Notes:
            Missing or unreadable JSON is treated as an empty recording
            index. If KittenTTS weights or dependencies are unavailable,
            ``self.model`` is left as ``None`` with a warning.
        """
        self.activity = activity
        self.verbose = verbose
        self.child = child
        self.gender = gender
        self.lanugage_speakers = lanugage_speakers
        self.language_speakers = self.lanugage_speakers
        print("Initializing speech ...")
        self.sample_rate = 0.1
        self.audio_objects: dict[str, dict[str, Any]] = {}
        self.recorded_audio: dict[Any, dict[str, str]] = {}
        self.keep_record = True
        if os.path.exists(recorded_speech_filename):
            try:
                with open(recorded_speech_filename, "r", encoding="utf-8") as f:
                    self.recorded_audio = json.load(f)
            except Exception:
                self.recorded_audio = {}
        else:
            self.recorded_audio = {}
            self.save_recorded_audio()
        self.set_activity(activity_name=activity)

        self.speaker_sample_rate = TTS_SAMPLE_RATE

        if SOUND_OPTION == "pygame":
            self._init_pygame_mixer()
            self.device_samplerate = self.speaker_sample_rate

        elif SOUND_OPTION == "sounddevice":
            speaker_device, self.device_samplerate = self.get_usb_speaker()
            sd.default.device = (None, speaker_device)

        self.languages: list[str] = ["en"]

        if _kittentts_ready():
            self.model: KittenTTSWrapper | None = KittenTTSWrapper()
        else:
            self.model = None
            logging.getLogger(__name__).warning(
                "KittenTTS weights or dependencies unavailable under "
                "Resources/kittentts/kitten-tts-nano-0.8-int8. "
                "Speech synthesis requires staged KittenTTS assets."
            )

        lang_entry = lanugage_speakers["en"][1]
        self.speaker = lang_entry.get(self.gender, next(iter(lang_entry.values())))
        self.wav_sr = lanugage_speakers["en"][2]

    def _init_pygame_mixer(self) -> None:
        """Initialize pygame using HDMI/DP SPDIF-compatible configurations.

        Each attempt resets the mixer and requests signed 16-bit audio with
        a 4096-sample buffer. The actual negotiated frequency is retained,
        rather than assuming that SDL accepted the requested frequency.

        Returns:
            None. Sets ``speaker_sample_rate`` and ``pygame_lock`` on success.
            If pygame or its mixer is unavailable, initializes ``pygame_lock``,
            logs a warning, and returns without changing the sample rate.

        Raises:
            RuntimeError: If pygame is available but all mixer configurations
                fail.
            Exception: If pygame itself cannot initialize.

        Notes:
            The missing-dependency path supports host development and simulation
            without pygame. It skips hardware initialization only; it does not
            emulate audio playback or suppress errors from installed hardware.
        """
        if pygame is None or mixer is None:
            # Keep the instance's synchronization primitive available even on
            # hosts without pygame, and avoid dereferencing a missing backend.
            self.pygame_lock = threading.Lock()
            logging.getLogger(__name__).warning(
                "pygame or its mixer is unavailable; skipping audio hardware "
                "initialization. pygame playback requires pygame to be installed."
            )
            return

        pygame.init()

        # 48 kHz is native to many HDMI/DP devices. Try mono/stereo variants
        # before falling back to 44.1 kHz and the synthesis backend's rate.
        configs = [
            (48000, -16, 2, 4096),
            (48000, -16, 1, 4096),
            (44100, -16, 2, 4096),
            (44100, -16, 1, 4096),
            (self.speaker_sample_rate, -16, 2, 4096),
            (self.speaker_sample_rate, -16, 1, 4096),
        ]

        candidate_devs: list[str | None] = [os.environ.get("AUDIODEV")]
        if platform.system() != "Windows":
            for fallback_dev in ("hw:0,0", "hw:1,0", "hw:2,0"):
                if fallback_dev not in candidate_devs:
                    candidate_devs.append(fallback_dev)

        for dev in candidate_devs:
            if dev:
                os.environ["AUDIODEV"] = dev
            for freq, size, channels, buf in configs:
                try:
                    mixer.quit()
                    mixer.pre_init(frequency=freq, size=size, channels=channels, buffer=buf)
                    mixer.init()
                    actual_freq, actual_size, actual_channels = mixer.get_init()
                    print(f"pygame mixer OK (dev={os.environ.get('AUDIODEV', 'default')}) — "
                          f"freq={actual_freq} size={actual_size} "
                          f"channels={actual_channels} buf={buf}")
                    self.speaker_sample_rate = actual_freq
                    self.pygame_lock = threading.Lock()
                    return
                except Exception as e:
                    print(f"pygame mixer attempt failed (dev={dev}, {freq} Hz, ch={channels}): {e}")

        raise RuntimeError(
            "Could not initialize pygame mixer on any ALSA device (gigi_out, hw:0,0, hw:1,0, hw:2,0). "
            "Run aplay -l and verify audio hardware.")

    def get_usb_speaker(self) -> tuple[int, int] | None:
        """Discover a sounddevice output, preferring DP then HDMI devices.

        The historical method name is retained even though the preferred
        devices are HDMI/DisplayPort outputs rather than necessarily USB.

        Returns:
            Device index and integer default sample rate, or ``None`` if no
            output-capable device is found.

        Raises:
            Exception: If PortAudio cannot enumerate devices.

        Notes:
            This method requires ``SOUND_OPTION == "sounddevice"``. The first
            output-capable device is used when no preferred name matches.
        """
        devices = sd.query_devices()

        for i, d in enumerate(devices):
            if d['max_output_channels'] > 0 and "dp" in d["name"].lower():
                print(f"Using HDMI speaker: {d['name']}")
                return i, int(d['default_samplerate'])

        for i, d in enumerate(devices):
            if d['max_output_channels'] > 0 and "hdmi" in d["name"].lower():
                print(f"Using USB speaker: {d['name']}")
                return i, int(d['default_samplerate'])

        for i, d in enumerate(devices):
            if d['max_output_channels'] > 0:
                print(f"Using default speaker: {d['name']}")
                return i, int(d['default_samplerate'])

        return None

    # --- Activity and persistent recording management ------------------------

    def set_activity(self, activity_name: str | None) -> None:
        """Select and create the activity's speech asset directory.

        Args:
            activity_name: Activity folder name, or ``None`` for the shared
                recorded-speech directory. Use trusted, filesystem-safe names.

        Returns:
            None. Updates the active path and ensures an index entry exists.

        Raises:
            OSError: If the speech directory cannot be created.
        """
        self.activity = activity_name
        if self.activity:
            self.activity_speech_path = base_assets_path + self.activity + "/speech/"
        else:
            self.activity_speech_path = recorded_speech_path
        if not os.path.exists(self.activity_speech_path):
            os.makedirs(self.activity_speech_path)
        if self.activity not in self.recorded_audio:
            self.recorded_audio[self.activity] = {}

    def save_recorded_audio(self) -> None:
        """Write the complete in-memory recording index as UTF-8 JSON.

        Returns:
            None.

        Raises:
            OSError: If the directory or JSON file cannot be written.
            TypeError: If the recording index contains nonserializable values.

        Notes:
            Writes are synchronous and are not atomic or thread-locked.
        """
        if not os.path.exists(recorded_speech_path):
            os.makedirs(recorded_speech_path)
        with open(recorded_speech_filename, "w", encoding="utf-8") as f:
            json.dump(self.recorded_audio, f)

    def save_audio_file(self, file: str, data: np.ndarray) -> None:
        """Write PCM-16 audio and optionally apply child-voice pitch modulation.

        The optional FFmpeg chain raises pitch by a factor of 1.3348 through
        sample-rate reinterpretation, resamples to 48 kHz, then compensates
        tempo by the inverse factor. Its reference rate is fixed at 48 kHz;
        it is intended for recordings written at that rate. A sibling temporary
        WAV prevents a failed conversion from replacing the original file.

        Args:
            file: Destination audio filename.
            data: Mono samples or sample-first multichannel audio, already
                sampled at ``speaker_sample_rate``.

        Returns:
            None. FFmpeg failures are printed and leave the original WAV.

        Raises:
            OSError: If the initial audio file cannot be written.
            Exception: If soundfile rejects the data or encoding.

        Notes:
            Pitch conversion requires ``child``, an importable ffmpeg-python
            package, and an FFmpeg executable. pygame text synthesis writes
            directly with soundfile and does not use this conversion helper.
        """
        sf.write(file, data, self.speaker_sample_rate, subtype='PCM_16')

        if self.child and IS_FFMPEG:
            ffmpeg_path = shutil.which("ffmpeg")
            target_dir = os.path.dirname(os.path.abspath(file))
            temp_out = os.path.join(target_dir, f"_child_tmp_{uuid.uuid4().hex[:8]}.wav")
            try:
                (
                    ffmpeg
                    .input(file)
                    .filter('asetrate', '48000*1.3348')
                    .filter('aresample', 48000)
                    .filter('atempo', 1 / 1.3348)
                    .output(temp_out)
                    .overwrite_output()
                    .run(cmd=ffmpeg_path, quiet=True)
                )
                if os.path.exists(temp_out):
                    shutil.move(temp_out, file)
            except Exception as e:
                print(f"[Speech] FFmpeg child pitch conversion failed: {e}")
                if os.path.exists(temp_out):
                    try:
                        os.remove(temp_out)
                    except Exception:
                        pass

    # --- TTS synthesis and file preparation ----------------------------------

    def generate_speech_text(
        self, text: str | None = None, file: str | None = None
    ) -> str:
        """Synthesize English text with KittenTTS, write WAV, and cache envelope.

        Args:
            text: Text accepted by the configured model. Supply meaningful,
                nonempty text for synthesis.
            file: Retained compatibility parameter; output naming is managed
                internally and this argument is not used.

        Returns:
            Generated WAV path. Persistent recordings use UUID filenames;
            nonpersistent synthesis uses ``../temp/output.wav``.

        Raises:
            Exception: If synthesis, file writing, envelope extraction, or
                backend sound loading fails.

        Notes:
            Matching text entries are replaced in the index, but their old
            files are not deleted. Playback data is resampled to the configured
            speaker rate before writing.
        """
        print("Generating speech ... ", text)
        if self.model is None:
            raise RuntimeError(
                "KittenTTS model is not loaded. Ensure weights are staged under "
                "Resources/kittentts/kitten-tts-nano-0.8-int8."
            )
        speed = float(os.environ.get("GIGI_TTS_SPEED", "1.0"))
        wav = self.model.synthesize(text=text, voice=self.speaker, speed=speed)

        # Duplicate mono synthesis into stereo for the pygame output path.
        stereo_audio = np.column_stack((wav, wav))

        if self.keep_record:
            audio_file = self.activity_speech_path + generate_random_filename(extension="wav")
            self.recorded_audio[self.activity] = {
                k: v for k, v in self.recorded_audio[self.activity].items() if v != text}
            self.recorded_audio[self.activity][audio_file] = text
            self.save_recorded_audio()
        else:
            audio_file = "../temp/output.wav"

        env_file = audio_file.replace(".wav", ".npy")

        if SOUND_OPTION == "sounddevice":
            play_data = stereo_audio[:, 0] if stereo_audio.ndim > 1 else stereo_audio
            if self.wav_sr != self.speaker_sample_rate:
                play_data = resample_linear(
                    play_data, orig_sr=self.wav_sr, target_sr=self.speaker_sample_rate)
            self.save_audio_file(audio_file, play_data)
            envelope = self.get_envelope(audio_file, y=wav, sr=self.speaker_sample_rate)
            if self.keep_record:
                np.save(env_file, envelope)
            self.audio_objects[audio_file] = {
                "data": play_data,
                "samplerate": self.speaker_sample_rate,
                "envelope": envelope,
            }

        elif SOUND_OPTION == "pygame":
            # Use the actual mixer rate to avoid speed/pitch changes on load.
            play_data = stereo_audio
            if self.wav_sr != self.speaker_sample_rate:
                mono = stereo_audio[:, 0] if stereo_audio.ndim > 1 else stereo_audio
                resampled = resample_linear(
                    mono, orig_sr=self.wav_sr, target_sr=self.speaker_sample_rate)
                play_data = np.column_stack((resampled, resampled))

            sf.write(file=audio_file, data=play_data, samplerate=self.speaker_sample_rate,
                     subtype='PCM_16')
            envelope = self.get_envelope(audio_file)
            if self.keep_record:
                np.save(env_file, envelope)
            self.audio_objects[audio_file] = {
                "sound": mixer.Sound(audio_file),
                "envelope": envelope,
            }

        return audio_file

    def generate_speech_file(
        self, file: str | None = None
    ) -> tuple[str | None, np.ndarray | None, int | None, np.ndarray | None]:
        """Prepare an existing audio file and optionally record it for reuse.

        Search order is the supplied path, the activity speech directory, and
        the shared audio directory. A rate mismatch is resampled and written
        back to the resolved source before recording/copying.

        Args:
            file: Existing audio path or basename. A filename must be supplied.

        Returns:
            ``(audio_file, data, samplerate, envelope)`` on success, or four
            ``None`` values if no file is found. For compatibility,
            ``samplerate`` is the originally read rate, even if the data and
            source file were resampled.

        Raises:
            TypeError: If no usable filename is supplied.
            OSError: If reading, writing, copying, or indexing fails.
            shutil.SameFileError: If recording would copy a file onto itself.
            Exception: If decoding or resampling fails.

        Notes:
            This method prepares assets but does not populate the playback
            cache itself. The original source may be modified in place.
        """
        if not os.path.exists(file):
            file = self.activity_speech_path + file.split('/')[-1]
        if not os.path.exists(file):
            file = audio_path + file.split('/')[-1]
        if not os.path.exists(file):
            print(f"ERROR: audio file {file.split('/')[-1]} not found!")
            return None, None, None, None

        data, samplerate = sf.read(file)
        if self.verbose:
            print("DEBUG: samplerate", samplerate)

        if self.keep_record:
            audio_file = self.activity_speech_path + file.split('/')[-1]
            if os.path.abspath(file) != os.path.abspath(audio_file):
                shutil.copy(file, audio_file)
        else:
            audio_file = file

        if samplerate != self.speaker_sample_rate:
            data = resample_linear(data, orig_sr=samplerate, target_sr=self.speaker_sample_rate)
            self.save_audio_file(audio_file, data)
            samplerate = self.speaker_sample_rate

        envelope = self.get_envelope(audio_file, y=data, sr=samplerate)

        if self.keep_record:
            env_file = audio_file.replace(".wav", ".npy")
            np.save(env_file, envelope)
            self.recorded_audio[self.activity] = {
                k: v for k, v in self.recorded_audio[self.activity].items()
                if v != file.split('/')[-1]}
            self.recorded_audio[self.activity][audio_file] = file.split('/')[-1]
            self.save_recorded_audio()
        else:
            audio_file = file

        return audio_file, data, samplerate, envelope

    # --- Playback cache management -------------------------------------------

    def update_audio_objects(
        self, file: str | None = None, text: str | None = None
    ) -> str | None:
        """Resolve recorded audio or generate assets for a playback request.

        Text matching takes precedence over filename matching. Existing
        recordings are only selected when their files still exist. Envelope
        sidecars are checked against the expected frame count; unreadable or
        stale sidecars are recomputed instead of being trusted.

        Args:
            file: Audio filename/path, or a recorded filename lookup value.
            text: Text to find in the recording index or synthesize. If both
                arguments are supplied, a supplied file can serve the text
                request when no indexed match is found.

        Returns:
            Resolved audio filename, or ``None`` when file preparation reports
            a missing file.

        Raises:
            Exception: If generation, loading, decoding, or persistence fails.
            UnboundLocalError: If neither a text nor file request is supplied.

        Notes:
            pygame file requests populate ``audio_objects``. In the legacy
            sounddevice path, an unrecorded file request only prepares the
            file; recorded-file and text requests populate the cache.
            A corrupt sounddevice text recording is removed and regenerated.
        """
        env_file = None
        found = False

        activity_records = self.recorded_audio.get(self.activity, {})
        if text is not None:
            pre_audio_file = [k for k, v in activity_records.items() if v == text]
            if pre_audio_file:
                candidate = pre_audio_file[0]
                if os.path.exists(candidate):
                    file = candidate
                    env_file = file.replace(".wav", ".npy")
                    print("Found record: ", file)
                    found = True
        elif file is not None:
            pre_audio_file = [k for k, v in activity_records.items() if v == file]
            for f in pre_audio_file:
                if os.path.exists(f):
                    file = f
                    env_file = file.replace(".wav", ".npy")
                    print("Found record: ", file)
                    found = True
                    break

        if text is not None:
            if file is None:
                audio_file = self.generate_speech_text(text=text)
            else:
                audio_file = file
                if SOUND_OPTION == "pygame":
                    envelope = None
                    if env_file and os.path.exists(env_file):
                        try:
                            envelope = np.load(env_file)
                            y, sr = sf.read(audio_file)
                            hop_length = int(sr * self.sample_rate)
                            expected_frames = int(np.ceil(len(y) / hop_length)) if hop_length > 0 else 1
                            if len(envelope) != expected_frames:
                                envelope = None
                        except Exception:
                            envelope = None
                    if envelope is None:
                        envelope = self.get_envelope(audio_file)
                    self.audio_objects[audio_file] = {
                        "sound": mixer.Sound(audio_file),
                        "envelope": envelope,
                    }
                elif SOUND_OPTION == "sounddevice":
                    loaded_audio = False
                    if os.path.exists(audio_file):
                        try:
                            data, samplerate = sf.read(audio_file)
                            print("Loading speech ...")
                            loaded_audio = True
                        except Exception as e:
                            print("Error reading audio file:", e)
                            os.remove(audio_file)
                            return self.update_audio_objects(text=text, file=None)

                    if loaded_audio:
                        if samplerate != self.speaker_sample_rate:
                            data = resample_linear(
                                data, orig_sr=samplerate, target_sr=self.speaker_sample_rate)
                            self.save_audio_file(audio_file, data)
                            samplerate = self.speaker_sample_rate

                        envelope = None
                        if env_file and os.path.exists(env_file):
                            try:
                                envelope = np.load(env_file)
                                hop_length = int(samplerate * self.sample_rate)
                                expected_frames = int(np.ceil(len(data) / hop_length)) if hop_length > 0 else 1
                                if len(envelope) != expected_frames:
                                    envelope = None
                            except Exception:
                                envelope = None

                        if envelope is None:
                            envelope = self.get_envelope(audio_file, y=data, sr=samplerate)
                            if self.keep_record and env_file:
                                np.save(env_file, envelope)

                        self.audio_objects[audio_file] = {
                            "data": data,
                            "samplerate": samplerate,
                            "envelope": envelope,
                        }
                    else:
                        audio_file = self.generate_speech_text(text=text)

        elif file is not None:
            if not found:
                if SOUND_OPTION == "sounddevice":
                    audio_file, data, samplerate, envelope = self.generate_speech_file(file=file)
                    if audio_file:
                        self.audio_objects[audio_file] = {
                            "audio": data,
                            "data": data,
                            "samplerate": samplerate,
                            "envelope": envelope,
                            "text": text,
                            "speaker": getattr(self, "speaker", None),
                            "language": getattr(self, "language", None),
                        }
                elif SOUND_OPTION == "pygame":
                    audio_file, data, samplerate, envelope = self.generate_speech_file(file=file)
                    if audio_file:
                        self.audio_objects[audio_file] = {
                            "sound": mixer.Sound(audio_file),
                            "envelope": envelope,
                        }
            else:
                audio_file = file
                data, samplerate = sf.read(file)

                if samplerate != self.speaker_sample_rate:
                    # The resampler accepts both sample-first and channel-first
                    # layouts; restore soundfile's sample-first layout here.
                    data = resample_linear(
                        data.T if data.ndim > 1 else data,
                        orig_sr=samplerate, target_sr=self.speaker_sample_rate).T
                    sf.write(file, data, self.speaker_sample_rate)
                    samplerate = self.speaker_sample_rate

                envelope = None
                if env_file and os.path.exists(env_file):
                    try:
                        envelope = np.load(env_file)
                        hop_length = int(samplerate * self.sample_rate)
                        expected_frames = int(np.ceil(len(data) / hop_length)) if hop_length > 0 else 1
                        if len(envelope) != expected_frames:
                            envelope = None
                    except Exception:
                        envelope = None
                if envelope is None:
                    envelope = self.get_envelope(file, y=data, sr=samplerate)
                    if self.keep_record and env_file:
                        np.save(env_file, envelope)

                if SOUND_OPTION == "pygame":
                    self.audio_objects[audio_file] = {
                        "sound": mixer.Sound(audio_file),
                        "envelope": envelope,
                    }
                elif SOUND_OPTION == "sounddevice":
                    self.audio_objects[audio_file] = {
                        "data": data,
                        "samplerate": samplerate,
                        "envelope": envelope,
                    }

        return audio_file

    # --- Amplitude envelope extraction ---------------------------------------

    def get_envelope(
        self,
        file: str,
        max_length: float = -1,
        y: Any = None,
        sr: float | None = None,
    ) -> np.ndarray:
        """Extract a normalized, amplified RMS envelope for robot expressions.

        Audio is folded to mono using the longer dimension as the sample axis.
        Nonoverlapping windows of ``int(sr * sample_rate)`` samples produce
        root-mean-square amplitudes, including a final partial window. The
        envelope is peak-normalized, multiplied by four, and capped at one.
        This emphasizes quieter speech for downstream expression animation.

        Args:
            file: Audio file read when both ``y`` and ``sr`` are omitted.
            max_length: Positive duration limit in seconds; nonpositive values
                disable truncation.
            y: Optional real numeric audio array. Supply ``sr`` alongside it.
            sr: Finite, positive sample rate corresponding to ``y``.

        Returns:
            One-dimensional float envelope in ``[0, 1]``. Empty audio produces
            an empty array. A nonpositive integer window length produces a
            single zero. Silence remains zero; nonfinite samples are treated
            as zero.

        Raises:
            ValueError: If audio dimensionality, sample rate, duration, or
                envelope window duration is invalid.
            TypeError: If samples are not real numeric data.
            OSError: If the audio file cannot be read.

        Example:
            >>> speech = Speech.__new__(Speech)
            >>> speech.sample_rate = 0.1
            >>> speech.get_envelope("", y=np.zeros(100), sr=1000)
            array([0.])
        """
        if y is None and sr is None:
            y, sr = sf.read(file)
        elif y is None or sr is None:
            raise ValueError("Audio data and its sample rate must be supplied together.")

        y = np.asarray(y)
        if y.ndim not in (1, 2):
            raise ValueError("Audio data must be one- or two-dimensional.")
        if not np.issubdtype(y.dtype, np.number) or np.iscomplexobj(y):
            raise TypeError("Audio data must contain real numeric samples.")
        try:
            sr = float(sr)
            max_length = float(max_length)
            window_duration = float(self.sample_rate)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Audio timing values must be finite numbers.") from exc
        if not math.isfinite(sr) or sr <= 0:
            raise ValueError("Sample rate must be a finite positive number.")
        if not math.isfinite(max_length) or not math.isfinite(window_duration):
            raise ValueError("Audio timing values must be finite numbers.")

        if max_length > 0:
            y = y[:int(sr * max_length)]

        # Float conversion prevents integer overflow during squaring. Invalid
        # samples must not poison peak normalization for the entire envelope.
        y = np.nan_to_num(
            y.astype(np.float64), nan=0.0, posinf=0.0, neginf=0.0)
        if y.size == 0:
            return np.zeros(0, dtype=np.float64)

        if y.ndim > 1:
            y = y.mean(axis=1) if y.shape[0] > y.shape[1] else y.mean(axis=0)

        hop_length = int(sr * window_duration)
        if hop_length <= 0:
            return np.array([0.0])

        num_frames = int(np.ceil(len(y) / hop_length))
        envelope = np.zeros(num_frames)
        for i in range(num_frames):
            start = i * hop_length
            end = min(start + hop_length, len(y))
            frame = y[start:end]
            if len(frame) > 0:
                # Scale first to avoid overflow when squaring large finite
                # samples; this is algebraically the same RMS calculation.
                peak = np.max(np.abs(frame))
                if peak > 0:
                    envelope[i] = peak * np.sqrt(np.mean((frame / peak)**2))

        # Retain the existing optional interpolation stage; a factor of one
        # leaves envelope timing aligned with the original window sequence.
        stretch_factor = 1.0
        if stretch_factor != 1.0 and len(envelope) > 1:
            old_indices = np.arange(len(envelope))
            new_length = int(len(envelope) * stretch_factor)
            new_indices = np.linspace(0, len(envelope) - 1, new_length)
            envelope = np.interp(new_indices, old_indices, envelope)

        max_val = np.max(envelope)
        if max_val > 0:
            envelope = envelope / max_val
        envelope = np.minimum(envelope * 4, 1.0)
        return envelope

    # --- Synchronous playback ------------------------------------------------

    def generate_audio(
        self,
        text: str | None = None,
        file: str | None = None,
        stop_event: threading.Event | None = None,
        stop_condition: Any = None,
        start_time_container: Any = None,
    ) -> None:
        """Resolve a speech request and block until playback handling completes.

        Args:
            text: Text to synthesize or resolve from the recording index.
            file: Audio filename/path used when text is not supplied.
            stop_event: Cooperative cancellation event polled during playback.
            stop_condition: Container supporting membership tests. If it
                contains ``"audio"``, completion sets ``stop_event``.
            start_time_container: Mutable indexable object whose item zero is
                assigned a wall-clock timestamp immediately before playback.

        Returns:
            None.

        Raises:
            KeyError: If resolution does not produce a loaded cache entry.
            Exception: If asset preparation or playback fails.

        Notes:
            pygame adds ``AUDIO_DELAY`` after playback or cancellation before
            signaling completion. The delay is not cancellation-aware.
        """
        file = self.update_audio_objects(text=text, file=file)

        if SOUND_OPTION == "pygame":
            sound = self.audio_objects[file]["sound"]
            with self.pygame_lock:
                if start_time_container is not None:
                    start_time_container[0] = time.time()
                sound.play()
                duration_ms = int(sound.get_length() * 1000)
                clock = pygame_time.Clock()
                elapsed = 0
                # Poll at approximately 30 Hz without a busy-wait. The lock
                # covers playback and its trailing expression-sync delay.
                while elapsed < duration_ms:
                    elapsed += clock.tick(30)
                    if stop_event is not None and stop_event.is_set():
                        sound.stop()
                        break
                if AUDIO_DELAY:
                    sleep_time.sleep(AUDIO_DELAY)
                if stop_condition is not None and "audio" in stop_condition and stop_event is not None:
                    stop_event.set()

        elif SOUND_OPTION == "sounddevice":
            self._sd_play(file, stop_event, start_time_container, stop_condition)

    def play_audio(
        self,
        file: str,
        stop_event: threading.Event | None = None,
        start_time_container: Any = None,
        stop_condition: Any = None,
    ) -> None:
        """Play an already-loaded cache entry without lookup or synthesis.

        Args:
            file: Key of an existing ``audio_objects`` entry.
            stop_event: Optional event requesting cancellation.
            start_time_container: Mutable container receiving the playback
                start timestamp at index zero.
            stop_condition: Container whose ``"audio"`` membership requests
                that playback completion set ``stop_event``.

        Returns:
            None.

        Raises:
            KeyError: If the requested cache entry is absent or incompatible
                with the selected backend.
            Exception: If the playback backend fails.

        Notes:
            pygame playback is serialized and includes ``AUDIO_DELAY``.
            sounddevice playback delegates to the shared PortAudio helper.
        """
        if SOUND_OPTION == "pygame":
            sound = self.audio_objects[file]["sound"]
            with self.pygame_lock:
                if start_time_container is not None:
                    start_time_container[0] = time.time()
                sound.play()
                duration_ms = int(sound.get_length() * 1000)
                clock = pygame_time.Clock()
                elapsed = 0
                while elapsed < duration_ms:
                    elapsed += clock.tick(30)
                    if stop_event is not None and stop_event.is_set():
                        sound.stop()
                        break
                if AUDIO_DELAY:
                    sleep_time.sleep(AUDIO_DELAY)
                if stop_condition is not None and "audio" in stop_condition and stop_event is not None:
                    stop_event.set()

        elif SOUND_OPTION == "sounddevice":
            self._sd_play(file, stop_event, start_time_container, stop_condition)

    def _sd_play(
        self,
        file: str,
        stop_event: threading.Event | None = None,
        start_time_container: Any = None,
        stop_condition: Any = None,
    ) -> None:
        """Play a sounddevice cache entry at the selected device's native rate.

        Args:
            file: Cache key containing ``data`` and ``samplerate``.
            stop_event: Optional event polled to stop the PortAudio stream.
            start_time_container: Mutable container receiving a wall-clock
                start timestamp at index zero.
            stop_condition: Container requesting event signaling when it
                contains ``"audio"``.

        Returns:
            None.

        Raises:
            KeyError: If the cache entry lacks playback data or its rate.
            Exception: If resampling, PortAudio playback, or polling fails.

        Notes:
            Conversion is performed on a local array without changing the
            cached source. Polling sleeps for 50 ms. Unlike pygame, this path
            has no trailing ``AUDIO_DELAY`` or per-instance playback lock;
            sounddevice convenience playback uses a shared stream.
        """
        data = self.audio_objects[file]["data"]
        src_rate = self.audio_objects[file]["samplerate"]
        if src_rate != self.device_samplerate:
            data = resample_linear(
                data.T if data.ndim > 1 else data,
                orig_sr=src_rate, target_sr=self.device_samplerate)
            if data.ndim > 1:
                # Restore PortAudio's expected (samples, channels) layout.
                if data.shape[0] < data.shape[1]:
                    data = data.T
        if start_time_container is not None:
            start_time_container[0] = time.time()
        sd.play(data, samplerate=self.device_samplerate)
        while sd.get_stream().active:
            if stop_event is not None and stop_event.is_set():
                sd.stop()
                break
            sleep_time.sleep(0.05)
        if stop_condition is not None and "audio" in stop_condition and stop_event is not None:
            stop_event.set()

    # --- Threaded playback helpers -------------------------------------------

    def audio_thread(
        self,
        text: str | None = None,
        file: str | None = None,
        stop_event: threading.Event | None = None,
        stop_condition: Any = None,
        start_time_container: Any = None,
    ) -> threading.Thread:
        """Create an unstarted thread for asset resolution and playback.

        Args:
            text: Text passed to ``generate_audio``.
            file: Audio filename/path passed to ``generate_audio``.
            stop_event: Shared cancellation event; a fresh event is created
                for this call when omitted.
            stop_condition: Completion-signaling container passed to playback.
            start_time_container: Shared mutable playback timestamp container.

        Returns:
            A non-daemon thread that the caller must start and optionally join.

        Notes:
            Fresh events avoid shared mutable defaults. Worker exceptions are
            handled by Python's thread exception hook, not returned by join.

        Example:
            >>> # With an initialized speech instance:
            >>> # event = threading.Event()
            >>> # worker = speech.audio_thread(text="Hello", stop_event=event)
            >>> # worker.start()
            >>> # worker.join()
        """
        if stop_event is None:
            stop_event = threading.Event()
        t = threading.Thread(
            target=self.generate_audio,
            args=(text, file, stop_event, stop_condition, start_time_container))
        return t

    def play_audio_thread(
        self,
        file: str,
        stop_event: threading.Event | None = None,
        start_time_container: Any = None,
        stop_condition: Any = None,
    ) -> threading.Thread:
        """Create an unstarted thread for a preloaded audio cache entry.

        Args:
            file: Key of the preloaded ``audio_objects`` entry.
            stop_event: Shared cancellation event, or ``None`` to create a
                fresh per-call event.
            start_time_container: Shared mutable playback timestamp container.
            stop_condition: Completion-signaling container passed to playback.

        Returns:
            A non-daemon thread targeting ``play_audio``, without TTS lookup
            or synthesis overhead.

        Notes:
            Caller-managed start/join behavior and thread exception handling
            are the same as for ``audio_thread``.
        """
        if stop_event is None:
            stop_event = threading.Event()
        t = threading.Thread(
            target=self.play_audio,
            args=(file, stop_event, start_time_container, stop_condition))
        return t

    def run_speech(
        self, text: str | None = None, file: str | None = None
    ) -> None:
        """Start a speech worker and block until that worker terminates.

        Args:
            text: Text to resolve or synthesize.
            file: Audio filename/path for a file-based request.

        Returns:
            None.

        Raises:
            RuntimeError: If the worker thread cannot be started.

        Notes:
            Playback/model exceptions occur inside the worker and are reported
            through the thread exception hook rather than re-raised here.
        """
        audio_thread = self.audio_thread(text, file)
        audio_thread.start()
        audio_thread.join()


# --- CLI entry point ---------------------------------------------------------

if __name__ == "__main__":
    # This smoke-test entry point uses the same hardware/model initialization
    # as the robot service. Quote multiword text as one command-line argument.
    speech = Speech(languages=["en"], child=False, verbose=True)
    speech.set_activity("test_speech")
    tts_text = sys.argv[1] if len(sys.argv) > 1 else None
    if tts_text is not None:
        speech.run_speech(text=tts_text)
    else:
        speech.run_speech(text="Test number one")
