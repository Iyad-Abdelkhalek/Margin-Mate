#!/bin/bash
# Margin Mate — macOS launcher. Make it runnable once with:
#   chmod +x start.command
# then double-click it in Finder.
cd "$(dirname "$0")"

# 3.13 specifically: some dependencies have no wheels for newer versions yet,
# and pip would try to build them from source.
PY=$(command -v python3.13 || command -v python3)
if [ -z "$PY" ]; then
  echo "Python 3 not found. Install Python 3.13 from python.org, then run this again."
  read -r -p "Press return to close."
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "First run — setting up…"
  "$PY" -m venv .venv
  ./.venv/bin/pip install --upgrade pip
  ./.venv/bin/pip install -r requirements.txt
fi

./.venv/bin/python app.py
read -r -p "Margin Mate closed. Press return."
