# robot-arm

Tools and agent workflows for controlling a **Hiwonder xArm 1S** desk arm with camera feedback.
The main package exposes the arm and camera through the Model Context Protocol (MCP), so an AI
agent can inspect a scene, plan movements, and verify the result.

> **Safety:** Real-arm movements, servo thresholds, and camera-to-robot calibration have not been
> verified on hardware. Start with `doctor`, calibrate safe joint limits before moving the arm, and
> keep its power switch within reach. Simulation results are not evidence that a motion is safe on
> the real arm.

## Quick start

Requires Python 3.10+ and macOS or Linux. For USB, connect the arm with a data cable and close the
Hiwonder control software first.

```bash
cd xarm1s-agent
./setup.sh
.venv/bin/xarm-agent doctor
```

`doctor` is read-only: it discovers the arm, reads its state, and saves a camera test image to
`~/.xarm_agent/doctor.jpg`. Check that image before attempting any movement.

To connect the MCP server to Claude Code:

```bash
claude mcp add xarm1s -- /absolute/path/to/robot-arm/xarm1s-agent/.venv/bin/xarm-agent serve
```

Start Claude Code from this repository's root so it loads the included agents and skills. For a
multi-step task, use `/arm-task <goal>`; for a single picture, pose, or nudge, ask directly. See
[`xarm1s-agent/README.md`](xarm1s-agent/README.md) for Bluetooth setup, calibration, camera
selection, Claude Desktop configuration, troubleshooting, and the full tool reference.

## Try it without hardware

The simulator provides a fake controller and a clearly labelled simulated camera view:

```bash
cd xarm1s-agent
.venv/bin/xarm-agent serve --simulate
```

Run the checked Nespresso rehearsal with:

```bash
.venv/bin/python examples/nespresso_demo.py
```

Task scenes export contracts, recovery guidance, traces, and validation reports. Their coordinates
and waypoints must **not** be replayed on real hardware. See
[`simulation-tasks/README.md`](simulation-tasks/README.md) for the task-data format and transfer
limitations.

## Tests

No arm or camera is required:

```bash
cd xarm1s-agent
python3 -m unittest discover -s tests -t .
```

The tests use fake HID devices and simulated controllers. They do not validate physical servo
behaviour or real-world safety.

## Repository layout

- [`xarm1s-agent/`](xarm1s-agent/) — Python package, MCP server, simulator, CLI, and tests.
- [`.claude/agents/`](.claude/agents/) — Read-only planning and verification subagents.
- [`.claude/skills/arm-task/`](.claude/skills/arm-task/) — Orchestrated multi-step arm workflow.
- [`simulation-tasks/`](simulation-tasks/) — Portable task bundles and rehearsal outputs.
- [`pi-arm/`](pi-arm/) — Model-driven simulation benchmarks and runner scripts.
- [`trace-viewer/`](trace-viewer/) — Tools for inspecting recorded traces.

For development and agent operating rules, see [`CLAUDE.md`](CLAUDE.md).
