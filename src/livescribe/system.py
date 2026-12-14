"""Capture everything playing on the default output."""
from __future__ import annotations

import subprocess
import threading

import numpy as np

from .config import FRAME_SAMPLES, SAMPLE_RATE


class SystemTap:
    def __init__(self, on_frame, device: str | None = None):
        self.on_frame = on_frame
        self.device = device
        self.proc: subprocess.Popen[bytes] | None = None
        self.thread: threading.Thread | None = None
        self.stopped = threading.Event()

    def _monitor(self) -> str:
        if self.device:
            return self.device
        proc = subprocess.run(
            ["pactl", "get-default-sink"], capture_output=True, text=True, timeout=5
        )
        sink = proc.stdout.strip()
        if not sink:
            raise RuntimeError("could not find the default output")
        return f"{sink}.monitor"

    def start(self) -> None:
        monitor = self._monitor()
        self.proc = subprocess.Popen(
            [
                "parec",
                f"--device={monitor}",
                "--format=float32le",
                f"--rate={SAMPLE_RATE}",
                "--channels=1",
                "--latency-msec=60",
                "--process-time-msec=20",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self.thread = threading.Thread(target=self._read, name="system-tap", daemon=True)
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
                except Exception as error:
                    print(f"system tap: {error}", flush=True)

    def stop(self) -> None:
        self.stopped.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
