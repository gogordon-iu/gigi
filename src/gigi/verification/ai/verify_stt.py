#!/usr/bin/env python3
"""Verify live English speech-to-text using Moonshine v2 and sounddevice."""

from __future__ import annotations

import queue
import threading
import time

import numpy as np

try:
    import sounddevice as sd
except ImportError:
    sd = None

try:
    import webrtcvad
except ImportError:
    webrtcvad = None

from gigi.perception.hearing import (
    INPUT_SAMPLE_RATE,
    MoonshineTranscriber,
    TARGET_SAMPLE_RATE,
    resample_audio,
)


class RealTimeSTT:
    """Capture mono microphone audio and transcribe chunks with Moonshine v2."""

    def __init__(self, arch: str | None = None, chunk_seconds: float = 2.0) -> None:
        if sd is None:
            raise ImportError("sounddevice is required for microphone verification.")
        self.model = MoonshineTranscriber(arch=arch)
        self.vad = webrtcvad.Vad(2) if webrtcvad is not None else None
        self.chunk_seconds = float(chunk_seconds)
        self.audio_queue: queue.Queue[np.ndarray] = queue.Queue()
        self._buf: list[np.ndarray] = []
        self.is_recording = False
        self._stop_event = threading.Event()

    def _callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        data = indata.flatten().copy()
        if data.size == 0:
            return
        self._buf.append(data)
        if sum(len(c) for c in self._buf) >= int(INPUT_SAMPLE_RATE * self.chunk_seconds):
            pcm_native = np.concatenate(self._buf).astype(np.int16)
            self._buf = []
            pcm_16k = resample_audio(pcm_native, INPUT_SAMPLE_RATE, TARGET_SAMPLE_RATE)
            self.audio_queue.put(pcm_16k.astype(np.float32) / 32768.0)

    def start_recording(self) -> None:
        """Stream from the default microphone until Ctrl+C."""
        self.is_recording = True
        self._stop_event.clear()

        def _worker() -> None:
            while not self._stop_event.is_set():
                try:
                    chunk = self.audio_queue.get(timeout=0.3)
                except queue.Empty:
                    continue
                text = self.model.transcribe(chunk, language="en")
                if text:
                    print(f"[Moonshine v2] {text}")

        worker = threading.Thread(target=_worker, daemon=True)
        worker.start()
        print("Recording with Moonshine v2... Press Ctrl+C to stop.")
        try:
            with sd.InputStream(
                samplerate=INPUT_SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=4096,
                callback=self._callback,
            ):
                while self.is_recording:
                    time.sleep(0.1)
        except KeyboardInterrupt:
            pass
        finally:
            self.is_recording = False
            self._stop_event.set()
            worker.join(timeout=2.0)
            self.model.close()


def main() -> None:
    RealTimeSTT().start_recording()


if __name__ == "__main__":
    main()
