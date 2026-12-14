"""Configuration and defaults."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

APP_NAME = "livescribe"
SAMPLE_RATE = 16000
CHANNELS = 1
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000

DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_NAME
MODEL_DIR = DATA_DIR / "models"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_NAME
CONFIG_FILE = CONFIG_DIR / "config.json"
TRANSCRIPT_DIR = DATA_DIR / "transcripts"
SOCKET_PATH = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "livescribe.sock"

UI_DEFAULTS = {
    "screen": 0,
    "position": "bottom-center",
    "dx": 0,
    "dy": 0,
    "font": "Sans",
    "font_size": 30,
    "opacity": 0.78,
    "pause": 0.45,
    "save": True,
    "engine": "utterance",
}


def load_ui() -> dict:
    data: dict = {}
    try:
        data = json.loads(CONFIG_FILE.read_text())
    except Exception:
        pass
    ui = dict(UI_DEFAULTS)
    for key in UI_DEFAULTS:
        if key in data:
            ui[key] = data[key]
    return ui


def save_ui(**changes) -> None:
    ui = load_ui()
    ui.update(changes)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(ui, indent=1) + "\n")

# Streaming defaults chosen for a ~1.5 s commit latency on a modern GPU.
WINDOW_SECONDS = 10.0
HOP_SECONDS = 0.5
MIN_WINDOW_SECONDS = 1.0
SILENCE_FINALIZE_SECONDS = 0.45
MAX_UTTERANCE_SECONDS = 12.0
STALE_RESET_DECODES = 3
SPEECH_RECENT_SECONDS = 2.5


def default_model() -> Path | None:
    """The model to use unless --model says otherwise."""
    env = os.environ.get("LIVESCRIBE_MODEL")
    if env:
        return Path(env).expanduser()
    if MODEL_DIR.is_dir():
        models = sorted(MODEL_DIR.glob("*.bin")) + sorted(MODEL_DIR.glob("*.ggml"))
        if models:
            return models[0]
    return None


def server_binary() -> Path | None:
    """whisper-server from a local build, or one on PATH."""
    env = os.environ.get("LIVESCRIBE_SERVER")
    if env:
        return Path(env).expanduser()
    root = Path(__file__).resolve().parents[2]
    candidate = root / ".build" / "whisper.cpp" / "build" / "bin" / "whisper-server"
    if candidate.exists():
        return candidate
    found = shutil.which("whisper-server")
    return Path(found) if found else None
