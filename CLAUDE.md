# robot-arm

Control of a Hiwonder xArm 1S desk arm (6 servos) from an AI agent, with a camera for sight.
Python package and MCP server: `xarm1s-agent/` (see its README).

## When the `xarm1s` MCP server is connected (you can move the arm)

Register the server under exactly the name `xarm1s`, because the subagents' tool lists use
`mcp__xarm1s__<tool>`:

```bash
claude mcp add xarm1s -- /full/path/to/xarm1s-agent/.venv/bin/xarm-agent serve
```

Run `claude` from this repo's root so `.claude/agents/` and `.claude/skills/` load, or copy those
folders to `~/.claude/`.

### Rules for the agent that moves the arm

- You are the **orchestrator**. Only you hold the movement tools (`move_servos`, `move_servo`,
  `nudge_servo`, `go_to_pose`, `move_tip`, `run_plan`, `grasp`, `measure_empty_grip`, `hold_position`). The four
  subagents in `.claude/agents/` are read-only by design (explicit tool lists with no movement tool).
  Do not give a subagent a movement tool, and do not use a wildcard like `mcp__xarm1s__*` in an
  agent's `tools`.
- For a multi-step physical goal, use `/arm-task <goal>` (or follow `.claude/skills/arm-task/SKILL.md`
  yourself): `arm_status` → `scene-analyst` → 2-3 `arm-planner` in parallel → `plan-critic` →
  `run_plan` in chunks → `step-verifier` after chunks that matter → replan on failure, at most twice.
- For a small job (one nudge, one picture, one saved pose) skip the pipeline. Latency was the main
  pain point: each full agent loop costs 30-60 s.
- Subagents do not see this conversation. Put the goal, scene report, joint notes and snapshot paths in
  every prompt. `recent_actions` is the shared log of what ran.
- Never trust joint numbers alone for a visual claim ("the charger is held"). Look at a picture.
- Direction of each joint (which way a positive change moves the gripper) is learned, not assumed.
  Keep "joint notes" and update them whenever a nudge shows what happened.
- Call `hold_position` at the first sign of something wrong (a blocked joint, a step error, a person
  or object in the way). It stops over USB; over Bluetooth it cannot always reach the arm, so remind
  the user to keep the power switch within reach.
- There is no go-limp tool on purpose, since a limp arm falls. `xarm-agent calibrate` is the user's job.
- `measure_empty_grip` needs the user's confirmation that nothing is between the fingers.

### Trying it without hardware

`xarm-agent serve --simulate` runs the same server against a simulated controller and a drawn
camera view (the picture says "SIMULATED CAMERA"). Use it to exercise agents and plans. It proves
nothing about the real arm.

Every task scene exposes the standard task bundle documented in `simulation-tasks/README.md`.
Before reusing a simulated task in the real world, give its contract and recovery playbook to the
planners and its success/failure evidence to the verifier. Synthetic coordinates and waypoints are
unverified hypotheses, never prerecorded real-arm commands. Run the checked Nespresso rehearsal
with `cd xarm1s-agent && .venv/bin/python examples/nespresso_demo.py`.

## When working on the code

```bash
cd xarm1s-agent
python3 -m unittest discover -s tests -t .      # needs bleak installed; no arm or camera needed
```

- Tests run against `tests/fake_hid.py` and `xarm_agent/sim.py`. Anything about real servo
  behaviour (stall thresholds in `Arm.grasp`, plausibility checks, speeds) is unverified on hardware.
- MCP SDK is v2.x: use `from mcp.server.mcpserver import MCPServer`. Tool errors must be `ToolError`
  (the `_friendly` decorator in `server.py` converts them) or the agent never sees the message.
- A plan step is `move | nudge | pose | grasp | wait` (see `xarm_agent/plan.py`). `dry_run_plan`
  must stay free of side effects: no movement, no camera.
- Keep `.claude/agents/*.md` tool lists in step with the tools in `server.py`.
