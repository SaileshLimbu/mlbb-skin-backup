#!/bin/bash
# Double-click to start the Extractor viewer (http://127.0.0.1:8766, or the next free port). Built zips go to android/.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up .venv..."
  python3 -m venv .venv && .venv/bin/pip install --quiet -r requirements.txt || { echo "Setup failed."; read -r; exit 1; }
fi
cd extractor || exit 1
export PORT="${PORT:-8766}"  # Skin Studio uses 8765
export OPEN_BROWSER=1  # the viewer opens the page once it knows its port
exec ../.venv/bin/python viewer/server.py "$@"
