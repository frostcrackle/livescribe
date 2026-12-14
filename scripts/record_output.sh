#!/usr/bin/env bash
# Record the default output's monitor to a 16 kHz mono WAV for offline testing.
# usage: record_output.sh OUT.wav SECONDS
set -euo pipefail
OUT="${1:?output wav}"
SECONDS_TO_RECORD="${2:?seconds}"
MONITOR="$(pactl get-default-sink).monitor"
exec timeout "$SECONDS_TO_RECORD" parec \
  --device="$MONITOR" \
  --format=s16le --rate=16000 --channels=1 \
  --latency-msec=60 --process-time-msec=20 \
  "$OUT"
