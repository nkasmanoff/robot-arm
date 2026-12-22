#!/bin/sh
# ./run.sh sim  NAME ["dx,dz,turn"] ["goal"]   rehearse in the simulator (pen shifted by cm, cm, degrees)
# ./run.sh real NAME "" ["goal"]               MOVES THE REAL ARM; stay by the power switch
# Env: ARM_MODEL (default openrouter/qwen/qwen4-35b-a3b), ARM_THINKING (low), ARM_MINUTES (12)
#      ARM_SCENE=pen|nespresso; ARM_AGENT_DOC=AGENT_NESPRESSO.md for the Nespresso task
#      ARM_CAMERAS: simulated cameras by index, e.g. "side,top" (presets side, front, top, corner)
#      ARM_CAMERA_NOTE: what the agent is told about the cameras (for a real run, describe yours)
set -eu
cd "$(dirname "$0")"
MODE=${1:?sim or real}; NAME=${2:?run name}; PEN=${3:-0,0,0}
SCENE=${ARM_SCENE:-pen}
DEFAULT_GOAL='Pick up the green highlighter and draw one clearly visible line, at least 3 cm long, on the white paper.'
if [ "$SCENE" = nespresso ]; then
  DEFAULT_GOAL='Load the visible pod into the Nespresso Essenza Mini, lock its lid, brew coffee, and visually verify the cup reaches 120 ml. Use the simulator only, then stop.'
fi
GOAL=${4:-$DEFAULT_GOAL}
case $MODE in sim|real) ;; *) echo "first argument must be sim or real" >&2; exit 2;; esac
[ -n "$PEN" ] || PEN=0,0,0
OUT="$PWD/runs/$(date +%Y%m%d-%H%M%S)-$MODE-$NAME"; mkdir -p "$OUT/home"
export PATH="$HOME/.local/node/bin:$HOME/.local/bin:$PATH"
CAMS=${ARM_CAMERAS:-side}
export XARM_MODE=$MODE XARM_SIM_SCENE=$SCENE XARM_SIM_PEN=$PEN XARM_SIM_LOG="$OUT/truth.json"
export XARM_SIM_POD=${XARM_SIM_POD:-0,0}
export XARM_AGENT_HOME="$OUT/home" XARM_SIM_CAMERAS=$CAMS
export XARM_SIM_ERROR=${XARM_SIM_ERROR:-0}
if [ -z "${ARM_CAMERA_NOTE:-}" ]; then
  ARM_CAMERA_NOTE=$(echo "$CAMS" | awk -F, '{s="Cameras:"; for(i=1;i<=NF;i++) s=s sprintf(" camera_index %d is the %s camera%s", i-1, $i, i<NF?";":"."); print s}')
fi
[ "$MODE" = real ] && [ "$CAMS" = side ] && ARM_CAMERA_NOTE=${ARM_CAMERA_NOTE_REAL:-"Cameras: use look with the default camera."}
echo "$ARM_CAMERA_NOTE" > "$OUT/camera_note.txt"
echo "run folder: $OUT"
pi -p --mode json --approve --no-context-files --no-skills --no-builtin-tools \
   --model "${ARM_MODEL:-openrouter/qwen/qwen4-35b-a3b}" --thinking "${ARM_THINKING:-low}" \
   --system-prompt "$(cat "${ARM_AGENT_DOC:-AGENT.md}"; echo; echo "$ARM_CAMERA_NOTE")" --session-dir "$OUT/session" "$GOAL" \
   < /dev/null > "$OUT/events.jsonl" 2> "$OUT/stderr.log" &
PID=$!
( sleep $(( ${ARM_MINUTES:-12} * 60 )); kill "$PID" 2>/dev/null && echo "stopped at the time limit" >> "$OUT/stderr.log" ) &
TIMER=$!
trap 'kill "$PID" "$TIMER" 2>/dev/null' INT TERM
CODE=0; wait "$PID" || CODE=$?
kill "$TIMER" 2>/dev/null || true
echo "pi exit code $CODE"
