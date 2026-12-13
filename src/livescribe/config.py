"""Configuration and defaults."""
from __future__ import annotations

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

# Streaming defaults chosen for a ~1.5 s commit latency on a modern GPU.
WINDOW_SECONDS = 10.0
HOP_SECONDS = 0.5
MIN_WINDOW_SECONDS = 1.0
SILENCE_FINALIZE_SECONDS = 0.8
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
