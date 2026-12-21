# xArm 1S: ideas to make it faster and more reliable

Written 2026-12-20, after the first session: Bluetooth control, a gripper test, one dragged charger, then one
successful pick-and-raise. Ordered roughly from "do next" to "longer term".

**Status, 2026-12-21** (subagent planning branch; all of it tested against the simulator only, none on the arm):

- Done: `look(crop, zoom, grid, save_as)`; `grasp` with stall detection and `measure_empty_grip`;
  `dry_run_plan` / `run_plan` (checked, chunked, stop on error, before/after snapshots); a session journal
  (`recent_actions`); Claude Code subagents (`scene-analyst`, `arm-planner`, `plan-critic`, `step-verifier`),
  the `/arm-task` skill and `CLAUDE.md`; `serve --simulate`.
- Not done: `move_tip(dx, dz)` (needs calibrated kinematics), `record`, camera by unique ID, closed-loop
  correction of joint shortfall, a second camera or fiducials, a keep-out zone, a kill switch, LeRobot/ACT,
  local models.
- Not the same as section 3: the subagents plan, but each step is still a tool call through Claude Code. A
  standalone program that holds the plan and runs the fast loop locally (calling a model only to plan
  or recover) would be the next step toward cutting the 30-60 s per step.

## What slowed us down today

| Problem | Cost | Fix (below) |
|---|---|---|
| One front-facing camera gave no depth; my geometry model was ~6 cm off on reach | First pick-up failed, dragged the charger | Two camera views, fiducial calibration |
| Every move was a full loop: plan with an LLM → command → photo → look | ~30–60 s per small step | A fast local control loop; the LLM only plans |
| Each script run reconnected over Bluetooth (3–20 s, one failed) | Minutes in total | One long-lived connection (the MCP server) |
| Joints stop 5–15 units short of their targets | Imprecise positioning | Closed-loop correction, calibration |
| Camera index flips when the iPhone connects | Two failed runs | Pick the camera by its unique ID, not a number |
| Wrist held at the 150 limit (not calibrated) | Gripper can't point straight down | Run `xarm-agent calibrate` |

## 1. Quick wins (an afternoon)

- **Run `xarm-agent calibrate`.** Real joint limits let the wrist point the gripper straight down, which makes
  grasping much simpler.
- **Keep the side-on camera view.** It was the single biggest improvement. Fix the Mac and the arm in place
  (tape marks on the table) so every session starts with the same geometry.
- **Pick the camera by its AVFoundation unique ID** (the FaceTime camera is
  `<your-camera-unique-id>`), not by index 0 or 1.
- **Add rubber pads to the gripper fingertips.** Today's grasp held by a corner; more friction gives more margin.
- **Use a good contrasting mat** (plain dark cloth or paper). The white charger on wood was easy; most objects
  won't be.
- **Add MCP tools that capture today's working tricks:**
  - `grasp(close_to=640)`: closes slowly and reports whether it is holding something. Stopping near 600 instead
    of ~623 meant the charger was held.
  - `look(crop=…, zoom=…)`: today almost every decision came from a zoomed crop.
  - `record(start|stop)`: video of the session, as the scratch scripts did.
  - `move_tip(dx, dz)`: relative Cartesian moves, which worked better than absolute joint targets.

## 2. Cameras and calibration (a weekend)

- **A second view.** Side-on plus top-down (or front) gives depth directly, with no guessing from occlusion.
  Options:
  - Your iPhone as a Continuity Camera on a small tripod (it already shows up as camera 0).
  - A cheap USB webcam on a desk clamp.
- **A wrist camera.** A small USB or ESP32 camera on the gripper makes the last 5 cm easy: centre the object in
  the frame, then close.
- **AprilTag / ArUco markers** (printed paper):
  - One on the base and a few on the table calibrate each camera's pose (OpenCV `solvePnP`).
  - One on the gripper lets the arm calibrate its own kinematics: move it through 30 poses, fit link lengths and
    zero offsets. This fixes the ~6 cm reach error.
  - With calibrated cameras, an object's pixel position converts directly to table coordinates (homography),
    so the arm can go straight there.
- **Correct the joint shortfall in a closed loop.** After each move, read the positions and send a small
  correction; or learn a per-joint offset table.

## 3. Software architecture: fast loop, slow brain

Today the LLM did everything, including fine positioning, one photo at a time. Split it:

```
LLM / VLM (slow, ~seconds)    "pick up the white charger, put it in the bowl"
        │  goal: object + target location
        ▼
Local controller (fast, 10–30 Hz on the Mac)
  detect object → table coordinates → IK → move → re-detect → correct → grasp → verify
        │
        ▼
xArm over Bluetooth (one persistent connection)
```

- **Local perception options**, cheapest first:
  - Colour or background subtraction against the mat.
  - An open-vocabulary detector (OWL-ViT, Grounding DINO, YOLO-World) for "find the charger".
  - SAM 2 for a precise outline.
- **Visual servoing:** move the gripper until the object sits between the fingers in both views, instead of
  computing one big move.
- **The LLM sees results, not every frame:** a before photo, an after photo and a short log.
- **Latency:** USB HID (with a real data cable) is lower and steadier than Bluetooth. Worth it once the loop is fast.

## 4. Learning from demonstrations

The arm can record its own demonstrations. `calibrate` already makes it go limp and reads positions while you
move it by hand.

- **Kinesthetic teaching:** put the arm in limp mode and record joint positions at ~20 Hz while both cameras
  record. Grasp by hand, or press a key to close the gripper.
- **Store episodes in the LeRobot dataset format** (Hugging Face `lerobot`). It doesn't support the xArm out of
  the box, but a robot class wrapping this driver is small.
- **Policies to try, smallest first:**
  - **ACT** (Action Chunking Transformer): trains on tens of demonstrations, runs fast.
  - **Diffusion Policy:** smoother, a bit heavier.
  - **A small open vision-language-action model** fine-tuned on your demonstrations: language-conditioned
    ("pick up the charger").
- **Hardware limit:** this Mac is an M1. Small policies (ACT, ~100M-parameter models) are realistic locally.
  Fine-tuning larger models is better done on a rented GPU, with inference back on the Mac.

## 5. Faster open-weight models

Model names change quickly; check what is current before choosing. The categories that matter:

| Role | What to look for | Runs where |
|---|---|---|
| Object finding | Open-vocabulary detectors / segmenters (OWL-ViT, Grounding DINO, YOLO-World, SAM 2) | Locally on the M1, near real time |
| Scene understanding / planning | A small open vision-language model (roughly 2–8B, quantised) | Locally via MLX or llama.cpp, ~seconds per call |
| End-to-end control | Open VLA models (e.g. SmolVLA, OpenVLA, π0-family), fine-tuned on your demos | Small ones locally; large ones on a GPU |

A sensible split: a large model like Claude for open-ended planning and recovering from surprises, and fast
local models for the inner loop.

## 6. Safety as it gets faster

- Keep the speed guard on, and set limits after `calibrate`.
- Add a "keep-out" zone on the table side nearest the user. Today the arm reached towards where you were sitting.
- Use a physical kill switch on the power lead. Over Bluetooth, a dropped link means software can't stop the arm.
- Track gripper force (stall position) so it never crushes something it wasn't meant to.

## Suggested order

1. Calibrate, fix the camera mounts, switch to camera unique IDs, add the four MCP tools. → Reliable picks in minutes, not tens of minutes.
2. Add a second camera and AprilTags; fit the kinematics. → Pixel-to-position in one move.
3. Build the local control loop with a detector. → Picks in seconds; the LLM only plans.
4. Record 20–50 demonstrations; train ACT. → A learned skill.
5. Try a small open VLA; add tasks with language instructions.
