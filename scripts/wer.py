#!/usr/bin/env python3
"""Word error rate of a transcript against an SRT window."""
from __future__ import annotations

import argparse
import re
from pathlib import Path


def sec(value: str) -> float:
    h, m, s = value.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s.replace(",", "."))


def normalize(text: str) -> list[str]:
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    return [w for w in text.split() if w]


def cues(path: Path) -> list[tuple[float, float, str]]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    out = []
    for block in re.split(r"\n\s*\n", raw):
        lines = block.strip().splitlines()
        idx = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if idx is None:
            continue
        start, end = [x.strip() for x in lines[idx].split("-->")]
        out.append((sec(start), sec(end), " ".join(lines[idx + 1 :]).strip()))
    return out


def wer(reference: list[str], hypothesis: list[str]) -> tuple[int, int, int, int]:
    rows, cols = len(reference) + 1, len(hypothesis) + 1
    dp = [[0] * cols for _ in range(rows)]
    for i in range(rows):
        dp[i][0] = i
    for j in range(cols):
        dp[0][j] = j
    for i in range(1, rows):
        for j in range(1, cols):
            dp[i][j] = min(
                dp[i - 1][j] + 1,
                dp[i][j - 1] + 1,
                dp[i - 1][j - 1] + (reference[i - 1] != hypothesis[j - 1]),
            )
    return dp[-1][-1], len(reference), 0, 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("hypothesis")
    parser.add_argument("srt")
    parser.add_argument("--start", type=float, required=True)
    parser.add_argument("--duration", type=float, required=True)
    args = parser.parse_args()

    start, end = args.start, args.start + args.duration
    reference = " ".join(
        text for a, b, text in cues(Path(args.srt)) if b >= start and a <= end
    )
    hypothesis = Path(args.hypothesis).read_text(encoding="utf-8", errors="replace")
    ref_words = normalize(reference)
    hyp_words = normalize(hypothesis)
    errors, total, _, _ = wer(ref_words, hyp_words)
    print(f"reference words: {total}")
    print(f"hypothesis words: {len(hyp_words)}")
    print(f"errors: {errors}")
    print(f"WER: {100.0 * errors / max(1, total):.2f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
