#!/usr/bin/env bash
# NexGuard camera detector (Mac / Linux). Examples:
#   ./detect.sh --source campus_clip.mp4 --start-time 2026-11-25T22:30:00 --show
#   ./detect.sh --source 0 --show
set -e
cd "$(dirname "$0")"
[ -f .venv/.installed ] || { echo "Run ./start.sh once first to install NexGuard."; exit 1; }
. .venv/bin/activate
python -m nexguard.detector "$@"
