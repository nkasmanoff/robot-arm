#!/usr/bin/env bash
set -euo pipefail

PI_HOST="${PI_HOST:-pi@raspberrypi.local}"
PI_PATH="${PI_PATH:-/home/pi/robot-arm}"

echo "Deploying robot-arm to $PI_HOST:$PI_PATH"
rsync -avz --exclude='.git' --exclude='__pycache__' --exclude='.venv' \
  ./perception_service ./simulation-tasks/desk_cleanup ./docs/perception_architecture.md \
  "$PI_HOST:$PI_PATH/"

echo "Done. On Pi, run:"
echo "  cd $PI_PATH"
echo "  source xarm1s-agent/.venv/bin/activate"
echo "  pip install -r perception_service/requirements_pi.txt"
