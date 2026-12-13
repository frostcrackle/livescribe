"""Enumerate applications that are currently producing audio, through pactl."""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field


@dataclass
class Stream:
    index: int
    sink_index: int
    sink_name: str
    sink_label: str
    app: str
    media: str
    pid: int | None = None


def _pactl_json(*args: str) -> list[dict]:
    proc = subprocess.run(
        ["pactl", "-f", "json", *args],
        capture_output=True,
        text=True,
        timeout=5,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pactl failed: {proc.stderr.strip()}")
    return json.loads(proc.stdout or "[]")


def _sink_map() -> dict[int, tuple[str, str]]:
    out: dict[int, tuple[str, str]] = {}
    for sink in _pactl_json("list", "sinks"):
        label = sink.get("properties", {}).get("device.description") or sink.get("name", "")
        out[int(sink["index"])] = (sink.get("name", ""), label)
    return out


def streams() -> list[Stream]:
    """Every playback stream, with the application name the user sees."""
    sinks = _sink_map()
    result: list[Stream] = []
    for item in _pactl_json("list", "sink-inputs"):
        props = item.get("properties", {})
        app = (
            props.get("application.name")
            or props.get("application.process.binary")
            or props.get("media.name")
            or "unknown"
        )
        sink_index = int(item.get("sink", 0))
        sink_name, sink_label = sinks.get(sink_index, (str(sink_index), "unknown"))
        pid_raw = props.get("application.process.id")
        result.append(
            Stream(
                index=int(item["index"]),
                sink_index=sink_index,
                sink_name=sink_name,
                sink_label=sink_label,
                app=str(app),
                media=str(props.get("media.name") or ""),
                pid=int(pid_raw) if pid_raw else None,
            )
        )
    return result


def applications() -> dict[str, list[Stream]]:
    """Group streams by application name, preserving order."""
    grouped: dict[str, list[Stream]] = {}
    for stream in streams():
        grouped.setdefault(stream.app, []).append(stream)
    return grouped


def resolve(name: str) -> str:
    """Resolve a case-insensitive substring to exactly one application name."""
    apps = applications()
    if name in apps:
        return name
    matches = [app for app in apps if name.lower() in app.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        available = ", ".join(sorted(apps)) or "none"
        raise SystemExit(f"no app matching {name!r} is playing audio (available: {available})")
    raise SystemExit(
        f"{name!r} is ambiguous: {', '.join(sorted(matches))}. Use the full application name."
    )
