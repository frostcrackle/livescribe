"""Utterance-at-a-time decoding.

Silero VAD cuts the audio at pauses; each whole utterance is decoded once by
Whisper with full context, so nothing is merged, re-flowed or rewritten. A line
appears when the speaker pauses (plus the decode time), which costs a little
latency and buys a large accuracy gain over sliding-window merging.
"""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

import numpy as np

from . import config
from .asr import RingBuffer
from .sounds import TAG_LABELS


class UtteranceEngine:
    def __init__(
        self,
        server,
        on_update,
        language: str | None = "en",
        min_silence: float = 0.5,
        min_speech: float = 0.25,
        max_utterance: float = 30.0,
        vad_model: Path | None = None,
        tagger=None,
        on_event=None,
    ):
        import sherpa_onnx

        model = Path(vad_model) if vad_model else config.MODEL_DIR / "vad" / "silero_vad.onnx"
        if not model.exists():
            raise FileNotFoundError(f"VAD model not found at {model}")
        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(model)
        cfg.silero_vad.threshold = 0.5
        cfg.silero_vad.min_silence_duration = min_silence
        cfg.silero_vad.min_speech_duration = min_speech
        self.vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)

        self.server = server
        self.on_update = on_update
        self.language = language
        self.max_utterance = max_utterance
        self.tagger = tagger
        self.on_event = on_event

        self.audio_time = 0.0
        self.last_speech_at = 0.0
        self.decodes = 0
        self.decode_seconds = 0.0
        self.lag = 0.0

        self.ring = RingBuffer(4.0)
        self.queue: queue.Queue[np.ndarray | None] = queue.Queue()
        self.worker = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker.start()

        self.last_sound_check = 0.0
        self.last_sound_tag = ""
        self.last_sound_at = -10.0

    # -- audio side -----------------------------------------------------
    def feed(self, samples: np.ndarray) -> None:
        self.audio_time += len(samples) / config.SAMPLE_RATE
        self.ring.write(samples)
        self.vad.accept_waveform(np.ascontiguousarray(samples, dtype=np.float32))
        while not self.vad.empty():
            segment = self.vad.front
            self.vad.pop()
            self.last_speech_at = self.audio_time
            self.queue.put(np.asarray(segment.samples, dtype=np.float32))
        self._maybe_tag()

    # -- decode side ----------------------------------------------------
    def _worker_loop(self) -> None:
        while True:
            samples = self.queue.get()
            if samples is None:
                break
            self._decode(samples)

    def _decode(self, samples: np.ndarray) -> None:
        if len(samples) < int(0.2 * config.SAMPLE_RATE):
            return
        limit = int(self.max_utterance * config.SAMPLE_RATE)
        for start in range(0, len(samples), limit):
            part = samples[start : start + limit]
            if len(part) < int(0.2 * config.SAMPLE_RATE):
                continue
            began = time.monotonic()
            try:
                result = self.server.infer(part, self.language)
            except Exception as error:
                print(f"utterance decode: {error}", flush=True)
                continue
            elapsed = time.monotonic() - began
            self.decode_seconds += elapsed
            self.decodes += 1
            self.lag = self.decode_seconds / max(1, self.decodes)
            text = " ".join(str(result.get("text") or "").split())
            if text:
                self.on_update("", text, "", True)

    # -- sound events ---------------------------------------------------
    def _maybe_tag(self) -> None:
        if self.tagger is None or self.on_event is None:
            return
        now = self.audio_time
        if now - self.last_sound_check < 0.8:
            return
        self.last_sound_check = now
        try:
            if self.vad.is_speech_detected():
                return
        except Exception:
            pass
        window = self.ring.last(1.0)
        if len(window) < int(0.8 * config.SAMPLE_RATE):
            return
        if float(np.sqrt(np.mean(window * window))) < 0.0025:
            return
        try:
            events = self.tagger.events(window)
        except Exception as error:
            print(f"sound: {error}", flush=True)
            self.tagger = None
            return
        speech = next((prob for name, prob in events if name == "Speech"), 0.0)
        event = next(
            ((name, prob) for name, prob in events if name in TAG_LABELS and prob >= 0.5),
            None,
        )
        if event is None or speech >= 0.15:
            return
        tag = TAG_LABELS[event[0]]
        if tag == self.last_sound_tag and now - self.last_sound_at < 4.0:
            return
        self.last_sound_tag = tag
        self.last_sound_at = now
        self.on_event(tag)

    # -- lifecycle ------------------------------------------------------
    def finish(self) -> None:
        """Flush the VAD and wait for queued utterances (offline runs)."""
        try:
            self.vad.flush()
            while not self.vad.empty():
                segment = self.vad.front
                self.vad.pop()
                self.queue.put(np.asarray(segment.samples, dtype=np.float32))
        except Exception as error:
            print(f"vad flush: {error}", flush=True)
        self.queue.put(None)
        self.worker.join(timeout=60)

    def stop(self) -> None:
        self.queue.put(None)
        self.worker.join(timeout=5)
