"""
Speech output and (optional) on-robot speech input for Guider-We.

Speech is short and sparse (plan R5): one-sentence safety messages and answers
to the user's questions. Urgent messages (stop / emergency) cut the queue.

TTS backends (``voice.tts``): ``espeak`` (espeak-ng, offline, fast), ``pyttsx3``,
``gigi`` (Gigi's own Piper/Silero voice, slower to load), ``none``. ``auto``
picks the first that works in that order: espeak -> pyttsx3 -> gigi.

STT (``voice.stt``): ``vosk`` (offline, uses Resources/vosk-model-small-en-us*)
or ``none``. The web dashboard's microphone button always works as well - it
uses the browser's speech recognition and sends text to ``/api/chat``.
"""

from __future__ import annotations

import json
import logging
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from gigi.guider.config import PROJECT_ROOT, VoiceConfig

logger = logging.getLogger(__name__)


class Speaker:
    def __init__(self, cfg: VoiceConfig, on_say: Optional[Callable[[str, bool], None]] = None):
        self.cfg = cfg
        self.on_say = on_say
        self.backend = "none"
        self._engine = None
        self._last: dict[str, float] = {}
        self._q: "queue.Queue[str]" = queue.Queue()
        self._proc: Optional[subprocess.Popen] = None
        self.muted = False
        self.busy = False  # True while audio is playing (listener ignores the mic)
        self._init_backend()
        self._thread = threading.Thread(target=self._run, name="guider-tts", daemon=True)
        self._thread.start()

    def _init_backend(self) -> None:
        order = ["espeak", "pyttsx3", "gigi"] if self.cfg.tts == "auto" else [self.cfg.tts]
        for b in order:
            try:
                if b == "espeak":
                    exe = shutil.which("espeak-ng") or shutil.which("espeak")
                    if not exe:
                        raise RuntimeError("espeak-ng not installed")
                    self._engine = exe
                elif b == "pyttsx3":
                    import pyttsx3  # type: ignore

                    self._engine = pyttsx3.init()
                    self._engine.setProperty("rate", self.cfg.rate_wpm)
                elif b == "gigi":
                    from gigi.expression.speech import Speech

                    self._engine = Speech(languages=["en"])
                    self._engine.set_activity("guider")
                elif b == "none":
                    pass
                else:
                    raise ValueError(b)
                self.backend = b
                break
            except Exception as exc:
                logger.info("TTS %s unavailable: %s", b, exc)
        logger.info("TTS backend: %s", self.backend)

    # ------------------------------------------------------------------
    def say(self, text: str, urgent: bool = False, dedupe: bool = True) -> bool:
        """Queue ``text``. Returns False if suppressed as a recent repeat."""
        if not text:
            return False
        now = time.time()
        if dedupe and now - self._last.get(text, 0) < self.cfg.repeat_cooldown_s:
            return False
        self._last[text] = now
        if urgent:
            self.interrupt()
        if self.on_say:
            try:
                self.on_say(text, urgent)
            except Exception:
                pass
        if not self.muted:
            self._q.put(text)
        return True

    def interrupt(self) -> None:
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()

    def _run(self) -> None:
        while True:
            text = self._q.get()
            self.busy = True
            try:
                if self.backend == "espeak":
                    self._proc = subprocess.Popen([self._engine, "-s", str(self.cfg.rate_wpm), text],
                                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    self._proc.wait()
                elif self.backend == "pyttsx3":
                    self._engine.say(text)
                    self._engine.runAndWait()
                elif self.backend == "gigi":
                    self._engine.run_speech(text=text)
                else:
                    logger.info("[SAY] %s", text)
            except Exception as exc:
                logger.warning("TTS failed: %s", exc)
            finally:
                self.busy = not self._q.empty()


class Listener:
    """Offline speech recognition with Vosk; calls ``on_text`` per utterance."""

    def __init__(self, cfg: VoiceConfig, on_text: Callable[[str], None]):
        self.cfg = cfg
        self.on_text = on_text
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.paused = False
        self.is_busy: Callable[[], bool] = lambda: False  # e.g. speaker is talking

    def start(self) -> bool:
        if self.cfg.stt != "vosk":
            return False
        path = Path(self.cfg.vosk_model_path) if self.cfg.vosk_model_path else None
        if path is None:
            cands = sorted((PROJECT_ROOT / "Resources").glob("vosk-model-small-en-us*"))
            path = cands[0] if cands else None
        if path is None or not path.exists():
            logger.error("Vosk model not found; set voice.vosk_model_path")
            return False
        self._thread = threading.Thread(target=self._run, args=(path,), name="guider-stt", daemon=True)
        self._thread.start()
        return True

    def _run(self, model_path: Path) -> None:
        try:
            import sounddevice as sd  # type: ignore
            from vosk import KaldiRecognizer, Model  # type: ignore
        except ImportError as exc:
            logger.error("Speech input needs vosk + sounddevice: %s", exc)
            return
        rec = KaldiRecognizer(Model(str(model_path)), 16000)
        q: "queue.Queue[bytes]" = queue.Queue()
        with sd.RawInputStream(samplerate=16000, blocksize=8000, dtype="int16", channels=1,
                               callback=lambda d, *_: q.put(bytes(d))):
            logger.info("Listening (Vosk, %s)", model_path.name)
            while not self._stop.is_set():
                data = q.get()
                if self.paused or self.is_busy():
                    continue
                if rec.AcceptWaveform(data):
                    text = json.loads(rec.Result()).get("text", "").strip()
                    if text:
                        self.on_text(text)

    def stop(self) -> None:
        self._stop.set()
