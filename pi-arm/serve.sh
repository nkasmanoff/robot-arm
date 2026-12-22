#!/bin/sh
# Started by pi. Anything except XARM_MODE=real is the simulator.
cd "$(dirname "$0")/../xarm1s-agent" || exit 1
if [ "$XARM_MODE" = real ]; then
  unset XARM_AGENT_HOME XARM_SIM_SCENE XARM_SIM_PEN XARM_SIM_POD XARM_SIM_LOG XARM_SIM_CAMERAS XARM_SIM_ERROR
  exec .venv/bin/xarm-agent serve
fi
export XARM_SIM_SCENE=${XARM_SIM_SCENE:-pen}
exec .venv/bin/xarm-agent serve --simulate
