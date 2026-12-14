#!/usr/bin/env bash
# Install the optional AudioSet sound-event tagger (sherpa-onnx) and its model.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
uv venv --system-site-packages --python 3.14 .venv
uv pip install --python .venv/bin/python sherpa-onnx
MODEL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/livescribe/models/audio-tagging"
mkdir -p "$MODEL_DIR"
cd "$MODEL_DIR"
if [ ! -f model.int8.onnx ]; then
  curl -L --fail -o tagging.tar.bz2 \
    https://github.com/k2-fsa/sherpa-onnx/releases/download/audio-tagging-models/sherpa-onnx-zipformer-small-audio-tagging-2024-04-15.tar.bz2
  tar xjf tagging.tar.bz2 --strip-components=1
  rm tagging.tar.bz2
fi
echo "sound tagging ready: $MODEL_DIR"
