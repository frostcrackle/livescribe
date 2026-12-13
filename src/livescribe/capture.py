"""Capture a PulseAudio/PipeWire monitor at 16 kHz mono float32."""
from __future__ import annotations

import subprocess
import threading

import numpy as np

from .config import FRAME_SAMPLES, SAMPLE_RATE


class Capture:
    def __init__(self, device: str, on_frame):
        self.device = device
        self.on_frame = on_frame
        self.proc: subprocess.Popen[bytes] | None = None
        self.thread: threading.Thread | None = None
        self.stopped = threading.Event()

    def start(self) -> None:
        cmd = [
            "parec",
            f"--device={self.device}",
            "--format=float32le",
            f"--rate={SAMPLE_RATE}",
            "--channels=1",
            "--latency-msec=60",
            "--process-time-msec=20",
        ]
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
        )
        self.thread = threading.Thread(target=self._read, name="capture", daemon=True)
        self.thread.start()

    def _read(self) -> None:
        assert self.proc and self.proc.stdout
        frame_bytes = FRAME_SAMPLES * 4
        buf = b""
        while not self.stopped.is_set():
            chunk = self.proc.stdout.read(frame_bytes - len(buf))
            if not chunk:
                break
            buf += chunk
            while len(buf) >= frame_bytes:
                samples = np.frombuffer(buf[:frame_bytes], dtype=np.float32).copy()
                buf = buf[frame_bytes:]
                try:
                    self.on_frame(samples)
                except Exception as error:  # never kill the reader on a consumer bug
                    print(f"capture: {error}", flush=True)

    def stop(self) -> None:
        self.stopped.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
