# xarm-agent: an AI agent for your xArm 1S, with eyes

Runs on your Mac. It gives an AI agent (Claude Code, Claude Desktop, any MCP client) tools to
move the Hiwonder xArm 1S over USB or Bluetooth and to take pictures with a Mac camera.

| Tool | What the agent can do |
|---|---|
| `arm_status` | read all 6 servo positions, limits, supply voltage, saved poses |
| `move_servos` / `move_servo` / `nudge_servo` | absolute or relative moves, with measured positions returned afterwards |
| `hold_position` | stop where the arm is (also stops a running plan) |
| `save_pose` / `go_to_pose` / `list_poses` | named poses (e.g. `home`, `gripper_open`) |
| `look` | take a picture; `crop=[x0,y0,x1,y1]`, `zoom`, `grid=true` (labelled in full-frame coordinates) and `save_as` for a kept copy |
| `dry_run_plan` | check a multi-step plan without moving: clamping, speeds, big jumps, predicted end positions, time |
| `run_plan` | run a checked plan in chunks of at most 6 steps, stopping on errors or a joint that ends far from its target; `snapshots=true` saves before/after pictures |
| `grasp` | close the gripper in small steps and report whether it stalled on something |
| `measure_empty_grip` | with the user's confirmation that the gripper is empty, record where it stops when closed on nothing, so `grasp` can say `holding` true/false |
| `recent_actions` | the journal of what was run recently (shared context for subagents) |

Servos: 1 gripper, 2 wrist roll, 3 wrist pitch, 4 elbow, 5 shoulder, 6 base. Positions are 0-1000
(1000 = 240 degrees). Hiwonder's parts list confirms servo 1 is the gripper and 6 sits at the base end;
the names for 2-5 follow the chain order and are unverified, so the agent is told to nudge and look
before trusting them. Edit `servo_names` in the config file if a label is wrong.

## Setup (about 5 minutes)

Arm: plug in its 7.5 V power adapter, switch it on, connect the micro-USB to the Mac (a data
cable, not charge-only). Quit the Hiwonder PC software if it is running; only one program can hold
the arm.

```bash
cd xarm1s-agent
./setup.sh                          # needs Python 3.10+  (brew install python@3.12 if missing)
.venv/bin/xarm-agent doctor         # read-only: finds the arm, reads positions, takes a camera test shot
```

`doctor` is the important step. It does not move anything. It saves a test picture to
`~/.xarm_agent/doctor.jpg`; open it and check the camera can see the arm. macOS will ask for camera
permission for Terminal the first time: allow it.

Then, once:

```bash
.venv/bin/xarm-agent doctor --nudge 3   # optional: wiggle servo 3 by 40 units to prove movement works
.venv/bin/xarm-agent cameras            # only if the picture was the wrong camera (iPhone via Continuity, etc.)
.venv/bin/xarm-agent set-camera 1       #   ...then choose the right index
.venv/bin/xarm-agent calibrate          # records safe joint limits by moving the arm by hand
```

`calibrate` makes the arm **go limp** so you can pose it by hand. Rest it in a low, folded position
and hold it before you confirm. You move each joint through the range you consider safe; those
become hard limits the agent cannot exceed. You can also record named poses there.

## Bluetooth instead of USB

```bash
.venv/bin/xarm-agent bluetooth     # arm switched on, Hiwonder phone app closed
.venv/bin/xarm-agent doctor
```

This remembers your arm; it is then used whenever the arm is not plugged in by USB. To force one or
the other, set `"connection"` to `"usb"` or `"bluetooth"` in the config file. If the Bluetooth link
drops, `hold_position` cannot reach the arm, so keep its power switch within reach.

## Connect the agent

Claude Code:
```bash
claude mcp add xarm1s -- /full/path/to/xarm1s-agent/.venv/bin/xarm-agent serve
```
Claude Desktop: add to `~/Library/Application Support/Claude/claude_desktop_config.json`, then quit
and reopen:
```json
{"mcpServers": {"xarm1s": {"command": "/full/path/to/xarm1s-agent/.venv/bin/xarm-agent", "args": ["serve"]}}}
```
(`setup.sh` printed both lines with the real path filled in.)

First things to say to it:
> Check the arm's status and look at the camera. Nudge the elbow a little, tell me which way it
> moved, then look again to confirm.

The agent is told to work this way: small moves, look after each one, learn which direction each
joint turns before bigger moves.

## Planning with subagents (Claude Code)

For goals that take several coordinated moves, the repo root has Claude Code subagents in
`.claude/agents/`, a skill in `.claude/skills/arm-task/`, and a `CLAUDE.md` with the rules. Start
`claude` **from the repo root** (or copy `.claude/agents` and `.claude/skills` to `~/.claude/`), and
register the MCP server under the name `xarm1s` as shown above. Then:

```
/arm-task put the white charger in the bowl
```

```
main agent (orchestrator, the only one that can move the arm)
 ├─ scene-analyst         looks, reports objects as coordinates on the camera frame
 ├─ arm-planner × 2-3     in parallel: "safest", "fastest", "observable"; each runs dry_run_plan
 ├─ plan-critic           checks all candidates, approves/fixes one, splits it into chunks
 ├─ run_plan (chunks of ≤6, before/after snapshots)
 └─ step-verifier         compares the pictures and joint readings with what was expected
```

The subagents have explicit read-only tool lists (a test in `tests/test_agent_files.py` fails if
one gains a movement tool). They do not see the conversation, so the orchestrator passes the goal,
scene report and what it has learned about each joint's direction in every prompt, and
`recent_actions` gives them the log of what ran. If a check fails the orchestrator calls
`hold_position`, updates what it knows, and replans, at most twice.

For small jobs (one nudge, one picture) the agent skips all this. Each extra agent costs time, and
the pipeline is for tasks where a wrong guess is more expensive than a minute of planning.

There is no calibrated mapping from camera pixels to joint positions, so the planners are told to
approach in stages and let the verifier check against zoomed pictures. That is the weakest part
of the system; see `IDEAS.md` for calibration with markers or a second camera.

## Trying it without the arm

```bash
.venv/bin/xarm-agent serve --simulate     # stdio MCP server against a simulated controller
```

It uses a drawn side view labelled "SIMULATED CAMERA" and a separate data folder
(`~/.xarm_agent_sim`), so your real config and poses are untouched. Set `XARM_SIM_OBJECT=575` to
pretend an object stops the gripper at that position. It is for trying agents and plans; it says
nothing about how the real arm behaves.

Task scenes are available with `XARM_SIM_SCENE=pen` and `XARM_SIM_SCENE=nespresso`. The latter
rehearses opening the top lever on a dimension-informed **Nespresso Essenza Mini** model, taking a
pod from a bowl, seating it, locking the lid, pressing brew, and confirming coffee in the cup. The
nominal 33 × 8.4 × 20.4 cm body proportions are stylised, not manufacturer CAD, and feature locations
must still be measured on the real machine:

```bash
XARM_SIM_SCENE=nespresso XARM_SIM_CAMERAS=corner,top .venv/bin/xarm-agent serve --simulate
.venv/bin/python examples/nespresso_demo.py   # checked simulator replay; exports data and pictures
```

Every scene exposes a standard task contract, recovery playbook, geometry estimates, ground truth,
and trace format. The Nespresso replay writes `../simulation-tasks/nespresso/`; see
`../simulation-tasks/README.md` for the rules applying to every new simulation. These artifacts are
for planning and verification prompts, not replaying simulated coordinates on real hardware.

## How it protects the arm

- Every target is clamped to your calibrated limits (conservative 150-850 until you calibrate).
- A speed guard stretches any move that would exceed ~96 degrees/second.
- Moves are refused if the arm's current position cannot be read.
- `run_plan` checks the whole plan before moving anything, runs at most 6 steps per call, and stops
  if a joint ends more than `plan_tolerance` (40) units from its target.
- `grasp` squeezes only a few units past the point where the fingers stall, to avoid stalling the
  gripper servo against an object.
- `hold_position` stops it. The agent is **not** given a "go limp" tool, since a limp arm falls.
- The camera is opened only while taking a picture.

Settings and poses live in `~/.xarm_agent/config.json` (speed guard, minimum move time, camera index).

## Raspberry Pi 5

The same code runs on a Pi 5 (Raspberry Pi OS Bookworm, 64-bit). Bluetooth uses BlueZ through
`bleak`. For the Pi camera module (ribbon cable), which plain OpenCV cannot open, install picamera2
**before** running setup:

```bash
sudo apt install python3-picamera2
./setup.sh                        # sees picamera2 and builds the venv with --system-site-packages
.venv/bin/xarm-agent bluetooth    # re-pair: on Linux the arm has a MAC address, not the Mac's ID
.venv/bin/xarm-agent cameras      # backend "auto" picks picamera2 when a camera module is present
```

Set the backend explicitly with `xarm-agent set-camera N --backend picamera2` (or `opencv` for a USB
webcam), or the `XARM_CAMERA_BACKEND` environment variable. Over USB instead of Bluetooth, Linux
needs a udev rule before a non-root user can open the arm's HID device.

## Troubleshooting

- **"No xArm controller found"**: arm switched on? Adapter plugged in? Data cable? The message lists
  the HID devices macOS can see. If the arm is on but missing, send me that line.
- **"could not open it"**: another program holds the arm. If not, allow your terminal under
  System Settings > Privacy & Security > Input Monitoring.
- **"No valid reply"**: the controller was found but did not answer the read command. Paste the
  `doctor` output back to me. Hiwonder documents a serial port for development on the 1S, and this
  USB protocol is community-documented, so this is the one thing I could not verify without your arm.
- **Camera fails or is black only inside Claude Desktop**: macOS ties camera permission to the app
  that launches the program. Use Claude Code from Terminal (which already has permission), or run
  `xarm-agent serve --http` in Terminal and `claude mcp add --transport http xarm1s http://127.0.0.1:8765/mcp`.
- **Arm beeps constantly**: Hiwonder's FAQ lists this for the 1S; their support address is
  support@hiwonder.com.
- **`No module named 'xarm_agent'`**: usually iCloud Drive hiding files in `.venv` (Python skips hidden
  `.pth` files). Re-run `./setup.sh`; it keeps the environment in `.venv.nosync`, which iCloud leaves alone.
- `pip` fails to build `hidapi`: run `xcode-select --install` and re-run `./setup.sh`.

## What was and was not verified

Tested here, against a simulated controller (no physical arm): packet encoding against the byte
layout documented for this controller family, position/battery parsing, limit clamping and the speed
guard, the pose tools, the calibrate flow, Bluetooth packet handling, plan checking and chunked
running, the `grasp` stall logic, the journal, the camera crop/zoom/grid output, the subagent files'
tool lists, and the MCP server end to end over stdio (`python -m unittest discover -s tests -t .`,
103 tests).

Not tested: a real xArm 1S, a real camera, and Claude Code actually loading and running the subagents
(they were written to its documented format but never launched here). The `grasp` stall thresholds
(`gap_units`, `squeeze_units`) are guesses until tried on the real gripper; `doctor` and a first
`grasp` with nothing in the gripper are the safe ways to find out.
