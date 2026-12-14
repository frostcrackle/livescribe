#!/usr/bin/env python3
"""Record one application's audio (not the whole desktop) to a 16 kHz WAV."""
from __future__ import annotations

import argparse
import time
import wave

import numpy as np

from livescribe.tap import PortTap


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("app")
    parser.add_argument("out")
    parser.add_argument("seconds", type=float)
    args = parser.parse_args()

    frames: list[np.ndarray] = []

    def on_frame(samples: np.ndarray) -> None:
        frames.append(samples)

    tap = PortTap(args.app, on_frame)
    tap.start()
    try:
        time.sleep(args.seconds)
    finally:
        tap.stop()

    audio = np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(args.out, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(pcm.tobytes())
    print(f"wrote {args.out}: {len(audio)/16000:.1f}s, {len(audio)} samples")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
