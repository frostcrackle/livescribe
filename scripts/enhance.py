#!/usr/bin/env python3
"""Denoise a 16 kHz mono WAV with sherpa-onnx GTCRN."""
import sys
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

MODEL = Path.home() / ".local/share/livescribe/models/speech-enhancement/gtcrn_simple.onnx"


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: enhance.py IN.wav OUT.wav", file=sys.stderr)
        return 2
    cfg = sherpa_onnx.OfflineSpeechDenoiserConfig(
        model=sherpa_onnx.OfflineSpeechDenoiserModelConfig(
            gtcrn=sherpa_onnx.OfflineSpeechDenoiserGtcrnModelConfig(model=str(MODEL)),
            num_threads=2,
            provider="cpu",
        )
    )
    if not cfg.validate():
        raise SystemExit("invalid speech enhancement config")
    denoiser = sherpa_onnx.OfflineSpeechDenoiser(cfg)
    with wave.open(sys.argv[1], "rb") as src:
        rate = src.getframerate()
        frames = src.readframes(src.getnframes())
        samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    result = denoiser(samples, rate)
    pcm = (np.clip(result.samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(sys.argv[2], "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(result.sample_rate)
        out.writeframes(pcm.tobytes())
    print(f"wrote {sys.argv[2]} ({len(result.samples)/result.sample_rate:.2f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
