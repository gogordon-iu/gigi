"""Verify microphone capture and offline Moonshine v2 English transcription."""

from __future__ import annotations

import numpy as np

try:
    import sounddevice as sd
except ImportError:
    sd = None

from gigi.perception.hearing import (
    INPUT_SAMPLE_RATE,
    MoonshineTranscriber,
    TARGET_SAMPLE_RATE,
    resample_audio,
)


def list_microphones() -> list[str]:
    """Return reported audio device names in sounddevice enumeration order."""
    if sd is None:
        raise ImportError("sounddevice is required for microphone discovery.")
    return [str(d["name"]) for d in sd.query_devices()]


def get_usb_microphone(mic_list: list[str]) -> tuple[int, str] | None:
    """Find the first device whose name contains ``USB``."""
    for i, name in enumerate(mic_list):
        if "USB" in name:
            return i, name
    print("No USB microphone found.")
    return None


def recognize_speech_from_microphone(mic_index: int, duration: float = 5.0) -> str:
    """Record a short mono clip and transcribe it offline with Moonshine v2."""
    if sd is None:
        raise ImportError("sounddevice is required for microphone capture.")
    print(f"Recording {duration:.1f}s from device #{mic_index}...")
    recording = sd.rec(
        int(INPUT_SAMPLE_RATE * duration),
        samplerate=INPUT_SAMPLE_RATE,
        channels=1,
        dtype="int16",
        device=mic_index,
    )
    sd.wait()

    pcm_16k = resample_audio(recording.flatten(), INPUT_SAMPLE_RATE, TARGET_SAMPLE_RATE)
    audio_float = pcm_16k.astype(np.float32) / 32768.0

    stt = MoonshineTranscriber()
    try:
        text = stt.transcribe(audio_float, language="en")
    finally:
        stt.close()

    print(f"Recognized speech: {text}")
    return text


if __name__ == "__main__":
    print("Scanning for available microphones...")
    microphones = list_microphones()
    if not microphones:
        print("No microphones detected. Please connect one and try again.")
    else:
        for idx, mic in enumerate(microphones):
            print(f"{idx}: {mic}")
        selected = get_usb_microphone(microphones)
        if selected is not None:
            recognize_speech_from_microphone(selected[0])
