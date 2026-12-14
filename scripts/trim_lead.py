#!/usr/bin/env python3
"""Trim leading silence from a 16 kHz mono WAV and print the offset."""
from __future__ import annotations

import sys
import wave

import numpy as np


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: trim_lead.py IN.wav OUT.wav", file=sys.stderr)
        return 2
    with wave.open(sys.argv[1], "rb") as src:
        rate = src.getframerate()
        samples = np.frombuffer(src.readframes(src.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    frame = int(rate * 0.02)
    count = len(samples) // frame
    rms = np.array(
        [float(np.sqrt(np.mean(samples[i * frame : (i + 1) * frame] ** 2))) for i in range(count)]
    )
    threshold = max(0.0025, float(np.percentile(rms, 20)) * 3.0)
    run = 0
    start = 0
    for i, value in enumerate(rms):
        if value > threshold:
            run += 1
            if run >= 8:  # 160 ms of audio
                start = max(0, (i - 6) * frame)
                break
        else:
            run = 0
    if start == 0:
        offset = 0.0
    else:
        offset = start / rate
    trimmed = samples[start:]
    pcm = (np.clip(trimmed, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(sys.argv[2], "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm.tobytes())
    print(f"offset {offset:.2f}s, kept {len(trimmed)/rate:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
