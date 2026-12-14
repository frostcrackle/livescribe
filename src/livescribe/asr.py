"""Streaming Whisper: a rolling window, decoded by whisper-server, committed with LocalAgreement.

Whisper is not a streaming model. We decode a window ending at the newest audio
every hop and only show words that two consecutive hypotheses agree on; the
tentative tail is shown dimmed. That is the same idea as LocalAgreement-2.
"""
from __future__ import annotations

import io
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.request
import uuid
import wave

import numpy as np

from .sounds import TAG_LABELS
from .config import (
    HOP_SECONDS,
    MAX_UTTERANCE_SECONDS,
    MIN_WINDOW_SECONDS,
    SAMPLE_RATE,
    SILENCE_FINALIZE_SECONDS,
    SPEECH_RECENT_SECONDS,
    STALE_RESET_DECODES,
    WINDOW_SECONDS,
)

_WORD_STRIP = re.compile(r"[^\w']+", re.UNICODE)


def _norm(word: str) -> str:
    return _WORD_STRIP.sub("", word).lower()


def _words(text: str) -> list[str]:
    return [w for w in text.split() if w]


def _display_merge(old: str, new: str) -> str:
    """Grow the displayed text; never replace it with a fragment or a revision.

    Whisper re-decodes a sliding window, so a hypothesis can lose its beginning or
    rewrite an early word. Replacing the caption with that makes the whole line
    jump. Here the text only ever grows: a hypothesis that extends what is shown
    replaces it, a shorter one is ignored, and a hypothesis that starts mid-line
    is stitched on by its overlap with the end of the shown text.
    """
    if not old:
        return new
    if old == new:
        return old
    old_words = old.split()
    new_words = new.split()
    old_norm = [_norm(w) for w in old_words]
    new_norm = [_norm(w) for w in new_words]
    if new_norm[: len(old_norm)] == old_norm:
        return new
    if old_norm[: len(new_norm)] == new_norm:
        return old
    for k in range(min(len(old_norm), len(new_norm)), 1, -1):
        if old_norm[-k:] == new_norm[:k]:
            return old + " " + " ".join(new_words[k:])
    return old


class RingBuffer:
    def __init__(self, seconds: float = 20.0, rate: int = SAMPLE_RATE):
        self.size = int(seconds * rate)
        self.rate = rate
        self.buf = np.zeros(self.size, dtype=np.float32)
        self.pos = 0
        self.total = 0

    def write(self, samples: np.ndarray) -> None:
        n = len(samples)
        if n >= self.size:
            self.buf[:] = samples[-self.size :]
            self.pos = self.total % self.size
            self.total += n
            return
        end = self.pos + n
        if end <= self.size:
            self.buf[self.pos : end] = samples
        else:
            split = self.size - self.pos
            self.buf[self.pos :] = samples[:split]
            self.buf[: end - self.size] = samples[split:]
        self.pos = end % self.size
        self.total += n

    def last_n(self, n: int) -> np.ndarray:
        n = min(max(n, 0), self.total, self.size)
        if n <= 0:
            return np.zeros(0, dtype=np.float32)
        start = (self.pos - n) % self.size
        if start < self.pos:
            return self.buf[start : self.pos].copy()
        return np.concatenate((self.buf[start:], self.buf[: self.pos]))

    def last(self, seconds: float) -> np.ndarray:
        return self.last_n(int(seconds * self.rate))


def wav_bytes(samples: np.ndarray) -> bytes:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)
    return buf.getvalue()


def _multipart(fields: dict[str, str], filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = "----livescribe" + uuid.uuid4().hex
    chunks = []
    for key, value in fields.items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        )
    chunks.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: audio/wav\r\n\r\n'
        ).encode()
    )
    chunks.append(content)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class WhisperServer:
    def __init__(self, binary, model, threads: int = 6, beam_size: int | None = None, prompt: str = ""):
        self.binary = str(binary)
        self.model = str(model)
        self.threads = threads
        self.beam_size = beam_size
        self.prompt = prompt
        self.proc: subprocess.Popen[bytes] | None = None
        self.port = 0

    def start(self, timeout: float = 45.0) -> None:
        self.port = _free_port()
        cmd = [
            self.binary,
            "-m",
            self.model,
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "-t",
            str(self.threads),
            "-mc",
            "0",  # every window is decoded independently
            "-sns",
        ]
        if self.beam_size:
            cmd += ["-bs", str(self.beam_size)]
        if self.prompt:
            cmd += ["--prompt", self.prompt]
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"whisper-server exited with {self.proc.returncode} while loading {self.model}"
                )
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.3):
                    return
            except OSError:
                time.sleep(0.15)
        self.stop()
        raise RuntimeError("whisper-server did not start in time")

    def infer(self, samples: np.ndarray, language: str | None = "en") -> dict:
        fields = {"temperature": "0.0", "response_format": "verbose_json"}
        if language:
            fields["language"] = language
        body, content_type = _multipart(fields, "audio.wav", wav_bytes(samples))
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/inference",
            data=body,
            headers={"Content-Type": content_type},
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


class Engine:
    """Feeds samples into a ring buffer and turns rolling hypotheses into captions."""

    def __init__(
        self,
        server: WhisperServer,
        on_update,
        language: str | None = "en",
        window: float = WINDOW_SECONDS,
        hop: float = HOP_SECONDS,
        pause: float = SILENCE_FINALIZE_SECONDS,
        tagger=None,
        on_event=None,
        stale_reset: int = STALE_RESET_DECODES,
        final_hypothesis: bool = False,
        always_decode: bool = False,
        filters: bool = True,
    ):
        self.server = server
        self.on_update = on_update
        self.language = language
        self.window = window
        self.hop = hop
        self.pause = pause
        self.stale_reset = stale_reset
        self.final_hypothesis = final_hypothesis
        self.always_decode = always_decode
        self.filters = filters
        self.tagger = tagger
        self.on_event = on_event
        self.last_sound_check = 0.0
        self.last_sound_tag = ""
        self.last_sound_at = -10.0
        self.non_speech = False

        self.ring = RingBuffer()
        self.audio_time = 0.0
        self.last_decode_at = 0.0
        self.last_speech_at = 0.0
        self.utterance_start = 0.0
        self.noise = 0.002
        self.lag = 0.0

        self.prev_line = ""
        self.current_text = ""
        self.current_display = ""
        self.stale_decodes = 0
        self.closed = False
        self.lock = threading.Lock()

        self.decodes = 0
        self.decode_seconds = 0.0
    def feed(self, samples: np.ndarray) -> None:
        rms = float(np.sqrt(np.mean(samples * samples))) if len(samples) else 0.0
        threshold = max(0.0035, self.noise * 4.0)
        began = self.audio_time
        with self.lock:
            self.ring.write(samples)
            self.audio_time += len(samples) / SAMPLE_RATE
            if rms > threshold and not self.non_speech:
                if began - self.last_speech_at > 0.5:
                    self.utterance_start = began
                self.last_speech_at = self.audio_time
                self.closed = False
            else:
                self.noise = 0.995 * self.noise + 0.005 * max(rms, 0.0002)

    # -- decode side ----------------------------------------------------
    def run(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            if self.tagger is not None and self.on_event is not None:
                self._maybe_sound()
            window = None
            start_audio = end_audio = 0.0
            with self.lock:
                ready = (
                    self.audio_time - self.last_decode_at >= self.hop
                    and self.audio_time >= MIN_WINDOW_SECONDS
                )
                if not self.always_decode:
                    ready = (
                        ready
                        and self.audio_time - self.last_speech_at <= SPEECH_RECENT_SECONDS
                        and not self.closed
                        and not self.non_speech
                    )
                if ready:
                    self.last_decode_at = self.audio_time
                    end_audio = self.audio_time
                    start_audio = max(self.utterance_start, end_audio - self.window)
                    window = self.ring.last_n(int((end_audio - start_audio) * SAMPLE_RATE))
                    if self.always_decode and float(np.sqrt(np.mean(window * window))) < 0.0015:
                        ready = False
            if ready and window is not None:
                try:
                    self._decode(window, start_audio, end_audio)
                except Exception as error:
                    print(f"asr: {error}", flush=True)
            self._maybe_finalize()
            with self.lock:
                overlong = self.audio_time - self.utterance_start > MAX_UTTERANCE_SECONDS
            if overlong:
                self._force_finalize()
            time.sleep(0.04)

    def _decode(self, window: np.ndarray, start_audio: float, end_audio: float) -> None:
        began = time.monotonic()
        result = self.server.infer(window, self.language)
        elapsed = time.monotonic() - began
        self.decodes += 1
        self.decode_seconds += elapsed

        raw_segments = result.get("segments") or []
        rms = float(np.sqrt(np.mean(window * window))) if len(window) else 0.0
        if self.filters:
            # Hallucinations live on silent stretches ("Thank you." at the end of a
            # window). Check each segment's own audio, not the window's average.
            segments = []
            floor = max(0.0022, self.noise * 2.5)
            for seg in raw_segments:
                if float(seg.get("no_speech_prob", 0.0)) >= 0.8:
                    continue
                start_s = max(0.0, float(seg.get("start", 0.0)))
                end_s = float(seg.get("end", start_s))
                a = int(start_s * SAMPLE_RATE)
                b = min(len(window), int(end_s * SAMPLE_RATE))
                if b > a:
                    seg_rms = float(np.sqrt(np.mean(window[a:b] ** 2)))
                    if seg_rms < floor:
                        continue
                segments.append(seg)
            if raw_segments and not segments:
                return
            text = " ".join(str(seg.get("text", "")).strip() for seg in segments).strip()
            if not text:
                text = str(result.get("text") or "").strip()
            no_speech = [float(seg.get("no_speech_prob", 0.0)) for seg in segments]
            if rms < 0.0015:
                return
            if no_speech and min(no_speech) > 0.75 and rms < 0.004:
                return
        else:
            text = " ".join(str(result.get("text") or "").strip().split())
            if rms < 0.0008:
                return
        text = " ".join(text.split())
        if os.environ.get("LIVESCRIBE_DEBUG"):
            print(f"debug: win={len(window)/SAMPLE_RATE:.1f}s rms={rms:.4f} text={text[:60]!r}", flush=True)
        if not text:
            return
        self.lag = elapsed
        with self.lock:
            self.current_text = text
            merged = _display_merge(self.current_display, text)
            if merged == self.current_display and text != self.current_display:
                # The hypothesis no longer overlaps what is shown (a revision or a
                # window that moved past it). Hold briefly, then catch up rather
                # than freeze until the next pause.
                self.stale_decodes += 1
                if self.stale_reset > 0 and self.stale_decodes >= self.stale_reset:
                    merged = text
                    self.stale_decodes = 0
            else:
                self.stale_decodes = 0
            self.current_display = merged
            shown = self.current_display
            prev_line = self.prev_line
        self.on_update(prev_line, shown, "", False)

    def _maybe_finalize(self) -> None:
        with self.lock:
            if not self.current_text:
                return
            probe = (self.current_text or self.current_display).rstrip()
            ended = probe.endswith((".", "!", "?"))
            # End a sentence at a short pause, but do not chop a phrase in half:
            # without sentence punctuation wait for a real stop (or the cap).
            limit = self.pause if ended else max(1.0, self.pause * 2)
            if self.audio_time - self.last_speech_at <= limit:
                return
            self.prev_line = self.current_text
            line = (
                self.current_text
                if self.final_hypothesis and self.current_text
                else (self.current_display or self.current_text)
            )
            self.current_text = ""
            self.current_display = ""
            self.stale_decodes = 0
            self.closed = True
            # Next utterance starts after this pause, not where the old one began.
            self.utterance_start = self.audio_time
        self.on_update("", line, "", True)

    def finish(self) -> None:
        """Close the last line at end of input (offline runs)."""
        self._force_finalize()

    def _maybe_sound(self) -> None:
        now = self.audio_time
        if now - self.last_sound_check < 0.8:
            return
        self.last_sound_check = now
        with self.lock:
            window = self.ring.last(1.0)
        if len(window) < int(SAMPLE_RATE * 0.8):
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
        if event is not None and speech < 0.15:
            # Music/cough/etc, not speech: stop Whisper decoding over it so it
            # cannot transcribe lyrics or hallucinate lines.
            with self.lock:
                self.non_speech = True
                self.last_speech_at = now - 100.0
                self.current_text = ""
                self.current_display = ""
                self.closed = True
                self.stale_decodes = 0
            tag = TAG_LABELS[event[0]]
            if tag != self.last_sound_tag or now - self.last_sound_at >= 4.0:
                self.last_sound_tag = tag
                self.last_sound_at = now
                self.on_event(tag)
        elif speech >= 0.3:
            with self.lock:
                self.non_speech = False
                self.last_speech_at = max(self.last_speech_at, now)
                self.closed = False

    def _force_finalize(self) -> None:
        """Close a line that has run too long even if the speaker never pauses."""
        with self.lock:
            if not (self.current_text or self.current_display):
                self.utterance_start = self.audio_time
                return
            self.prev_line = self.current_text
            line = (
                self.current_text
                if self.final_hypothesis and self.current_text
                else (self.current_display or self.current_text)
            )
            self.current_text = ""
            self.current_display = ""
            self.stale_decodes = 0
            self.closed = True
            self.utterance_start = self.audio_time
        self.on_update("", line, "", True)
