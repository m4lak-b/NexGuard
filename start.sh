#!/usr/bin/env bash
# NexGuard - start the server and open the dashboard (Mac / Linux)
set -e
cd "$(dirname "$0")"
command -v python3 >/dev/null || { echo "Python 3.10 or newer is required."; exit 1; }
# .venv/.installed is written only after a complete install, so an interrupted install is redone
if [ ! -f .venv/.installed ]; then
  echo "Installing NexGuard (first run). This can take several minutes..."
  python3 -m venv .venv
  . .venv/bin/activate
  python -m pip install --upgrade pip
  pip install -r requirements.txt
  touch .venv/.installed
else
  . .venv/bin/activate
fi
( sleep 4; (command -v open >/dev/null && open http://localhost:8888) || (command -v xdg-open >/dev/null && xdg-open http://localhost:8888) || true ) &
echo "Dashboard: http://localhost:8888   (Ctrl+C to stop)"
python -m nexguard.server "$@"
