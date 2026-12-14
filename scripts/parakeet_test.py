#!/usr/bin/env python3
"""Decode a 16 kHz WAV with Parakeet TDT v2 (sherpa-onnx), split at silences."""
from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

MODEL = Path.home() / ".local/share/livescribe/models/parakeet-v2"


def chunks(samples: np.ndarray, rate: int = 16000, max_s: float = 30.0, gap_s: float = 0.35) -> list[np.ndarray]:
    frame = int(rate * 0.02)
    count = len(samples) // frame
    rms = np.array([float(np.sqrt(np.mean(samples[i * frame:(i + 1) * frame] ** 2))) for i in range(count)])
    floor = max(0.0025, float(np.percentile(rms, 20)) * 2.5)
    cuts = [0]
    quiet = 0
    for i, value in enumerate(rms):
        if value < floor:
            quiet += 1
            if quiet == int(gap_s / 0.02) and i * frame - cuts[-1] > rate * 1.0:
                cuts.append(i * frame)
        else:
            quiet = 0
    cuts.append(len(samples))
    # enforce max length
    final = []
    for a, b in zip(cuts, cuts[1:]):
        while b - a > max_s * rate:
            final.append((a, a + int(max_s * rate)))
            a += int(max_s * rate)
        final.append((a, b))
    return [samples[a:b] for a, b in final if b - a > rate * 0.2]


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: parakeet_test.py IN.wav OUT.txt", file=sys.stderr)
        return 2
    t0 = time.time()
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(MODEL / "encoder.int8.onnx"),
        decoder=str(MODEL / "decoder.int8.onnx"),
        joiner=str(MODEL / "joiner.int8.onnx"),
        tokens=str(MODEL / "tokens.txt"),
        num_threads=4,
        sample_rate=16000,
        feature_dim=80,
        decoding_method="greedy_search",
        model_type="nemo_transducer",
    )
    print(f"load {time.time()-t0:.2f}s")
    with wave.open(sys.argv[1], "rb") as src:
        rate = src.getframerate()
        samples = np.frombuffer(src.readframes(src.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    parts = chunks(samples, rate)
    print(f"audio {len(samples)/rate:.1f}s, {len(parts)} chunks")
    texts = []
    total = 0.0
    for i, part in enumerate(parts):
        start = time.time()
        stream = recognizer.create_stream()
        stream.accept_waveform(rate, part)
        recognizer.decode_stream(stream)
        total += time.time() - start
        text = stream.result.text.strip()
        texts.append(text)
        print(f"chunk {i+1}/{len(parts)} {len(part)/rate:.1f}s -> {text[:70]}")
    Path(sys.argv[2]).write_text("\n".join(texts) + "\n", encoding="utf-8")
    print(f"decode {total:.2f}s, RTF {total/(len(samples)/rate):.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
