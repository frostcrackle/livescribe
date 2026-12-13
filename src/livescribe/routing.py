"""Per-application capture.

PipeWire can record a single application's stream, but not through the PulseAudio
protocol that parec speaks: `parec --device=<app>` would silently record the
default source. The robust portable method is to give the application a private
virtual sink, move its streams there, and record that sink's monitor. A loopback
into the sink the app was using keeps the audio audible.
"""
from __future__ import annotations

import atexit
import subprocess
from dataclasses import dataclass

from . import apps

SINK_NAME = "livescribe"
SINK_LABEL = "Livescribe"


def _pactl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=10)


def cleanup_stale() -> None:
    """Remove modules a previous crash left behind and free anything stuck on them."""
    sinks = apps._pactl_json("list", "sinks")
    sink_index = next((int(s["index"]) for s in sinks if s.get("name") == SINK_NAME), None)
    if sink_index is not None:
        default = _pactl("get-default-sink").stdout.strip()
        for item in apps._pactl_json("list", "sink-inputs"):
            if int(item.get("sink", -1)) == sink_index:
                _pactl("move-sink-input", str(item["index"]), default)
    for module in apps._pactl_json("list", "modules"):
        args = str(module.get("argument", ""))
        if f"source={SINK_NAME}.monitor" in args or f"sink_name={SINK_NAME}" in args:
            _pactl("unload-module", str(module["index"]))


@dataclass
class _Moved:
    index: int
    sink: str


class AppRoute:
    """Route one application's playback through a private sink while capturing."""

    def __init__(self, app_name: str):
        self.app_name = app_name
        self.return_sink = ""
        self.moved: list[_Moved] = []
        self.sink_module: int | None = None
        self.loop_module: int | None = None
        self.active = False

    @property
    def monitor(self) -> str:
        return f"{SINK_NAME}.monitor"

    def start(self) -> None:
        cleanup_stale()
        current = [s for s in apps.streams() if s.app == self.app_name]
        if not current:
            raise RuntimeError(f"{self.app_name} is not playing audio right now")
        self.return_sink = current[0].sink_name or _pactl("get-default-sink").stdout.strip()

        proc = _pactl(
            "load-module",
            "module-null-sink",
            f"sink_name={SINK_NAME}",
            f"sink_properties=device.description={SINK_LABEL}",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"could not create the capture sink: {proc.stderr.strip()}")
        self.sink_module = int(proc.stdout.strip())

        proc = _pactl(
            "load-module",
            "module-loopback",
            f"source={self.monitor}",
            f"sink={self.return_sink}",
            "latency_msec=20",
        )
        if proc.returncode != 0:
            self._unload_sink()
            raise RuntimeError(f"could not create the loopback: {proc.stderr.strip()}")
        self.loop_module = int(proc.stdout.strip())

        for stream in current:
            self._move(stream.index, SINK_NAME, stream.sink_name)

        self.active = True
        atexit.register(self.stop)

    def _move(self, index: int, sink: str, remember: str | None = None) -> None:
        proc = _pactl("move-sink-input", str(index), sink)
        if proc.returncode == 0 and remember is not None:
            self.moved.append(_Moved(index, remember))

    def sync(self) -> None:
        """Adopt streams the app opened after we started (a new tab, a new file)."""
        if not self.active:
            return
        for stream in apps.streams():
            if stream.app == self.app_name and stream.sink_name != SINK_NAME:
                self._move(stream.index, SINK_NAME, stream.sink_name)

    def stop(self) -> None:
        if not self.active and self.sink_module is None:
            return
        self.active = False
        for moved in reversed(self.moved):
            _pactl("move-sink-input", str(moved.index), moved.sink)
        self.moved.clear()
        if self.loop_module is not None:
            _pactl("unload-module", str(self.loop_module))
            self.loop_module = None
        self._unload_sink()

    def _unload_sink(self) -> None:
        if self.sink_module is not None:
            _pactl("unload-module", str(self.sink_module))
            self.sink_module = None
