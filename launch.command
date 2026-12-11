#!/bin/bash
set -e
cd "$(dirname "$0")"
if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
  echo "FFmpeg is required. Install it with: brew install ffmpeg"
  read -rp "Press Enter to exit..."
  exit 1
fi
if ! command -v python3 >/dev/null; then
  echo 'Python 3 is required. Install it with: brew install python'
  read -rp 'Press Enter to exit...'
  exit 1
fi
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
# Install only when requirements.txt changes, so later launches work offline.
if ! cmp -s requirements.txt .venv/requirements.installed; then
  # The build environment is made with uv and has no pip.
  if command -v uv >/dev/null; then
    uv pip install -q --python .venv/bin/python -r requirements.txt
  else
    python -m pip install -q -r requirements.txt
  fi
  cp requirements.txt .venv/requirements.installed
fi
(sleep 2; open http://127.0.0.1:8765) &
echo 'Bounce will open at http://127.0.0.1:8765'
python server.py
