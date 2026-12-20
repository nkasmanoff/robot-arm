#!/usr/bin/env bash
# One-time setup (macOS, or Linux / Raspberry Pi): creates .venv, installs dependencies, prints the
# commands to connect an AI agent. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")"

PY=""
VENV_ARGS=""
PIP_ARGS=""
# Raspberry Pi camera module: picamera2 comes from apt and is built for the system Python,
# so use that Python and let the venv see system packages. Keep the system numpy too:
# picamera2's compiled parts break if pip swaps in an incompatible numpy.
if [ "$(uname -s)" = "Linux" ] && /usr/bin/python3 -c 'import picamera2' >/dev/null 2>&1; then
  PY=/usr/bin/python3
  VENV_ARGS="--system-site-packages"
  echo "picamera2 found: the venv will use the system Python and its packages."
  NUMPY_VERSION="$($PY -c 'import numpy; print(numpy.__version__)')"
  echo "numpy==$NUMPY_VERSION" > .pip-constraints.txt
  PIP_ARGS="-c .pip-constraints.txt"
elif [ "$(uname -s)" = "Linux" ]; then
  echo "Note: picamera2 not found. For a Raspberry Pi camera module run:"
  echo "  sudo apt install python3-picamera2   and then re-run ./setup.sh"
fi
[ -n "$PY" ] || for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1 \
     && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer is required."
  echo "macOS: brew install python@3.12   Linux: sudo apt install python3 python3-venv"
  echo "then re-run ./setup.sh"
  exit 1
fi

echo "Using $($PY --version) at $(command -v $PY)"
# The environment lives in .venv.nosync, with .venv as a link to it. iCloud Drive (which
# syncs ~/Desktop and ~/Documents when that option is on) marks files inside folders such
# as .venv as hidden, and Python 3.12+ ignores hidden .pth files, so the installed
# `xarm-agent` would fail with "No module named 'xarm_agent'". iCloud leaves *.nosync alone.
if [ -d .venv ] && [ ! -L .venv ]; then
  echo "Replacing the old .venv folder with .venv.nosync (it is rebuilt below)."
  rm -rf .venv
fi
"$PY" -m venv $VENV_ARGS .venv.nosync
ln -sfn .venv.nosync .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet $PIP_ARGS -e .
rm -f .pip-constraints.txt
# Clear any hidden flag set before this layout was used (macOS only).
if [ "$(uname -s)" = "Darwin" ]; then chflags -R nohidden .venv.nosync 2>/dev/null || true; fi

BIN="$PWD/.venv/bin/xarm-agent"
cat <<EOF

Installed. Next steps (arm powered on; micro-USB data cable, or Bluetooth after
running "$BIN bluetooth"):

  1. Read-only check of the arm and camera:
       $BIN doctor
  2. Pick the camera that can see the arm (only if doctor's picture is wrong):
       $BIN cameras
       $BIN set-camera N
  3. Record safe joint limits (the arm goes limp, support it first):
       $BIN calibrate
  4. Connect your AI agent.

     Claude Code:
       claude mcp add xarm1s -- $BIN serve
EOF
if [ "$(uname -s)" = "Darwin" ]; then
cat <<EOF

     Claude Desktop: add this to ~/Library/Application Support/Claude/claude_desktop_config.json
       {"mcpServers": {"xarm1s": {"command": "$BIN", "args": ["serve"]}}}
     then quit and reopen Claude Desktop.
EOF
fi
cat <<EOF

See README.md for troubleshooting.
EOF
