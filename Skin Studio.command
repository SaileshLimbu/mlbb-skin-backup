#!/bin/bash
# Double-click to start Skin Studio. First run creates .venv with UnityPy (needed for Android -> iOS conversion).
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up .venv with UnityPy..."
  python3 -m venv .venv && .venv/bin/pip install --quiet "UnityPy>=1.25,<1.26" || { echo "Setup failed."; read -r; exit 1; }
fi
exec .venv/bin/python scripts/skin_studio.py "$@"
