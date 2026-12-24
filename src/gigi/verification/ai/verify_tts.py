"""Verify offline KittenTTS (24 kHz English) synthesis and WAV generation."""

from __future__ import annotations

import numpy as np

from gigi.expression.speech import KittenTTSWrapper

try:
    import soundfile as sf
except (ImportError, OSError) as exc:
    sf = None
    _soundfile_error: Exception | None = exc
else:
    _soundfile_error = None


SAMPLE_TEXT: str = (
    "Hello! I am Gigi, and my new offline KittenTTS voice is ready to play."
)


def test_kitten_tts(output_path: str = "test.wav", voice: str = "Bella") -> np.ndarray:
    """Synthesize a sample English phrase with KittenTTS and write a 24 kHz WAV."""
    tts = KittenTTSWrapper()
    wav = tts.synthesize(SAMPLE_TEXT, voice=voice)
    if sf is None:
        raise RuntimeError(f"soundfile unavailable: {_soundfile_error}")
    sf.write(output_path, wav, KittenTTSWrapper.SAMPLE_RATE, subtype="PCM_16")
    print(
        f"[PASS] KittenTTS synthesized {len(wav)/KittenTTSWrapper.SAMPLE_RATE:.2f}s "
        f"({KittenTTSWrapper.SAMPLE_RATE} Hz) -> {output_path}"
    )
    return wav


def main() -> None:
    test_kitten_tts()


if __name__ == "__main__":
    main()
