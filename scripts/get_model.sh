#!/usr/bin/env bash
# Download a whisper.cpp model into the livescribe model directory.
set -euo pipefail
MODEL="${1:-ggml-large-v3-turbo-q5_0.bin}"
DIR="${XDG_DATA_HOME:-$HOME/.local/share}/livescribe/models"
mkdir -p "$DIR"
if [ -f "$DIR/$MODEL" ]; then
  echo "already present: $DIR/$MODEL"
  exit 0
fi
URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/$MODEL"
echo "downloading $MODEL"
curl -L --fail --progress-bar -o "$DIR/$MODEL.part" "$URL"
mv "$DIR/$MODEL.part" "$DIR/$MODEL"
ls -lh "$DIR/$MODEL"
