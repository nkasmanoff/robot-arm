#!/usr/bin/env bash
# One-time setup on the Mac: creates .venv, installs dependencies, prints the
# commands to connect an AI agent. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1 \
     && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer is required (macOS ships an older one)."
  echo "Install it with:  brew install python@3.12   then re-run ./setup.sh"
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
"$PY" -m venv .venv.nosync
ln -sfn .venv.nosync .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -e .
# Clear any hidden flag set before this layout was used.
chflags -R nohidden .venv.nosync 2>/dev/null || true

BIN="$PWD/.venv/bin/xarm-agent"
cat <<EOF

Installed. Next steps (arm powered on + plugged in by micro-USB):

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

     Claude Desktop: add this to ~/Library/Application Support/Claude/claude_desktop_config.json
       {"mcpServers": {"xarm1s": {"command": "$BIN", "args": ["serve"]}}}
     then quit and reopen Claude Desktop.

See README.md for troubleshooting.
EOF
