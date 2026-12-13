"""Capture one application's audio by tapping its PipeWire output ports.

Moving a stream with `pactl move-sink-input` is reverted when EasyEffects (or
another filter graph) pins it. Instead we create a capture stream with autoconnect
off and link the application's output ports into it. The application keeps playing
to its normal sink, untouched; PipeWire fans the audio out to us as a second copy.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time

import numpy as np

from .config import FRAME_SAMPLES, SAMPLE_RATE


def _dump() -> list[dict]:
    proc = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=10)
    return json.loads(proc.stdout or "[]")


def _props(obj: dict) -> dict:
    return obj.get("info", {}).get("props", {})


class PortTap:
    def __init__(self, app_name: str, on_frame, rate: int = SAMPLE_RATE):
        self.app_name = app_name
        self.on_frame = on_frame
        self.rate = rate
        self.proc: subprocess.Popen[bytes] | None = None
        self.node_id: int | None = None
        self.input_port: int | None = None
        self.reader: threading.Thread | None = None
        self.linker: threading.Thread | None = None
        self.stopped = threading.Event()
        self.linked: set[int] = set()
        self.lock = threading.Lock()

    # -- lifecycle ------------------------------------------------------
    def start(self, timeout: float = 6.0) -> None:
        self.proc = subprocess.Popen(
            [
                "pw-record",
                "--raw",
                f"--rate={self.rate}",
                "--channels=1",
                "--format=f32",
                "-P",
                "node.autoconnect=false",
                "/dev/stdout",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self.reader = threading.Thread(target=self._read, name="tap-read", daemon=True)
        self.reader.start()
        self.node_id = self._wait_for_capture(timeout)
        self.linker = threading.Thread(target=self._link_loop, name="tap-link", daemon=True)
        self.linker.start()
        self.sync_once()

    def _wait_for_capture(self, timeout: float) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc and self.proc.poll() is not None:
                detail = ""
                if self.proc.stderr is not None:
                    detail = self.proc.stderr.read().decode(errors="replace").strip()[:400]
                raise RuntimeError(f"pw-record exited before capturing: {detail}")
            try:
                dump = _dump()
            except Exception:
                time.sleep(0.2)
                continue
            candidates = []
            for obj in dump:
                props = _props(obj)
                if (
                    props.get("media.class") == "Stream/Input/Audio"
                    and "pw-record" in (props.get("node.name") or "")
                ):
                    candidates.append((obj, props))
            for obj, props in candidates:
                pid = props.get("application.process.id")
                if pid is None or str(pid) == str(self.proc.pid):
                    return int(obj["id"])
            if candidates:
                return int(candidates[-1][0]["id"])
            time.sleep(0.15)
        raise RuntimeError("could not find the capture stream in PipeWire")

    def _read(self) -> None:
        assert self.proc and self.proc.stdout
        frame_bytes = FRAME_SAMPLES * 4
        buf = b""
        while not self.stopped.is_set():
            chunk = self.proc.stdout.read(frame_bytes - len(buf))
            if not chunk:
                break
            buf += chunk
            if len(buf) >= frame_bytes:
                samples = np.frombuffer(buf[:frame_bytes], dtype=np.float32).copy()
                buf = buf[frame_bytes:]
                try:
                    self.on_frame(samples)
                except Exception as error:
                    print(f"tap: {error}", flush=True)

    # -- linking --------------------------------------------------------
    def _app_node_matches(self, props: dict) -> bool:
        for key in ("application.name", "application.process.binary"):
            value = props.get(key)
            if value and str(value).lower() == self.app_name.lower():
                return True
        return False

    @staticmethod
    def _ports(dump: list[dict], node_id: int) -> list[tuple[int, str, str]]:
        result = []
        for obj in dump:
            props = _props(obj)
            if props.get("node.id") != node_id:
                continue
            result.append(
                (int(obj["id"]), str(props.get("port.name", "")), str(props.get("port.direction", "")))
            )
        return result

    def sync_once(self) -> None:
        if self.node_id is None or self.stopped.is_set():
            return
        dump = _dump()
        capture_inputs = [
            pid for pid, _name, direction in self._ports(dump, self.node_id) if direction == "in"
        ]
        if not capture_inputs:
            return
        target = self.input_port if self.input_port in capture_inputs else capture_inputs[0]
        self.input_port = target

        for obj in dump:
            props = _props(obj)
            if props.get("media.class") != "Stream/Output/Audio":
                continue
            if not self._app_node_matches(props):
                continue
            node_id = int(obj["id"])
            for pid, _name, direction in self._ports(dump, node_id):
                if direction != "out":
                    continue
                with self.lock:
                    if pid in self.linked:
                        continue
                proc = subprocess.run(
                    ["pw-link", str(pid), str(target)], capture_output=True, text=True
                )
                if proc.returncode == 0:
                    with self.lock:
                        self.linked.add(pid)

    def _link_loop(self) -> None:
        while not self.stopped.wait(1.0):
            try:
                self.sync_once()
            except Exception as error:
                print(f"tap: {error}", flush=True)

    def stop(self) -> None:
        self.stopped.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
