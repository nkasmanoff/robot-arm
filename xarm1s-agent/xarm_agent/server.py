"""MCP server: lets an AI agent move the xArm 1S and look through a camera."""
from __future__ import annotations

import asyncio
import functools
import inspect
import os
import re
import threading
from datetime import datetime

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import camera, config, journal, kin, plan
from .arm import SERVO_IDS, Arm, ArmError, ArmIOError, degrees, to_range

INSTRUCTIONS = """\
You control a Hiwonder xArm 1S desk robot arm and can see through a camera.

Servos: 1 gripper, 2 wrist roll, 3 wrist pitch, 4 elbow, 5 shoulder, 6 base rotation.
Positions are servo units 0-1000 (1000 = 240 degrees, 500 = centre), not degrees.

How to work safely:
- Call arm_status first. Then call look to see the arm and its surroundings.
- Which direction a joint turns for a higher number is NOT known in advance. Use
  nudge_servo with a small delta (30-60), call look, and note the direction before
  making bigger moves.
- Move one or two joints at a time and look after each move. Do not assume a move
  worked; check positions_after and the picture.
- Moves are clamped to joint limits and slowed by a speed guard; read the 'notes'
  field of every result.
- The camera may not be pointed at the arm. If you cannot see it, say so and ask the
  user to reposition the camera instead of guessing.
- Keep payloads light and stop (hold_position) if anything looks wrong.

Multi-step jobs (pick and place):
- Write the job as a list of steps, check it with dry_run_plan (nothing moves), then run it
  with run_plan a few steps at a time and look between chunks. Do not run a plan you have
  not checked.
- look takes crop=[x0,y0,x1,y1] (fractions of the full frame), zoom, and grid=true. The grid
  is labelled with full-frame coordinates, so you can say where something is and zoom in.
- look(save_as="before_step3") keeps the picture on disk so a second agent can compare
  before and after. recent_actions shows what has already been done.
- grasp closes the gripper gently and reports whether something stopped it.
- move_tip places the fingertips by centimetres in the arm's own frame, so you need not work out
  joint angles; arm_status reports the tip in the same frame.
"""

mcp = MCPServer("xarm1s", instructions=INSTRUCTIONS)

# Tools that only read state are left out of the session journal.
_NOT_LOGGED = {"arm_status", "list_poses", "recent_actions", "dry_run_plan"}
_SUMMARY_KEYS = ("commanded", "positions_after", "notes", "pose", "saved", "holding_at", "started_at",
                 "duration_ms", "stalled", "holding", "stopped_at", "target", "ran", "next_index", "done",
                 "stopped", "warnings", "saved_gripper_empty_closed", "snapshots")


def _summarize(result):
    if isinstance(result, dict):
        return {k: result[k] for k in _SUMMARY_KEYS if k in result}
    if isinstance(result, list):
        return [item for item in result if isinstance(item, str)]
    return type(result).__name__


def _friendly(fn):
    """Report arm / camera / config problems to the agent with their real message (the SDK hides
    the text of any exception that is not a ToolError), and journal what each tool did."""
    signature = inspect.signature(fn)
    name = fn.__name__

    def log(args, kwargs, ok, summary):
        if name in _NOT_LOGGED:
            return
        try:
            bound = dict(signature.bind_partial(*args, **kwargs).arguments)
        except TypeError:
            bound = {}
        journal.record(name, bound, ok, summary)

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            result = await fn(*args, **kwargs)
        except (RuntimeError, OSError) as exc:   # ArmError, CameraError, bad config JSON, USB errors
            log(args, kwargs, False, str(exc))
            raise ToolError(str(exc)) from exc
        log(args, kwargs, True, _summarize(result))
        return result
    return wrapper


_state: dict = {"arm": None}
_state_lock = threading.Lock()
_plan_lock = threading.Lock()


def _simulating() -> bool:
    return os.environ.get("XARM_SIMULATE") == "1"


def _get_arm() -> Arm:
    with _state_lock:
        if _state["arm"] is None:
            if _simulating():
                from . import sim
                _state["arm"] = sim.make_arm()
            else:
                _state["arm"] = Arm.connect(serial=os.environ.get("XARM_SERIAL") or None)
        arm = _state["arm"]
        arm.cfg = config.load()  # pick up calibration changes without a restart
        return arm


def _drop_arm() -> None:
    with _state_lock:
        arm, _state["arm"] = _state["arm"], None
    if arm is not None:
        try:
            arm.close()
        except Exception:
            pass


def _with_arm(fn):
    """Run fn(arm); if the USB / Bluetooth link failed, drop it so the next call reconnects."""
    arm = _get_arm()
    try:
        return fn(arm)
    except (ArmIOError, OSError):
        _drop_arm()
        raise


def _clean_pose_name(name: str) -> str:
    name = (name or "").strip().lower()
    if not name or len(name) > 40:
        raise ArmError("Pose name must be 1-40 characters.")
    return name


def _status(arm: Arm) -> dict:
    cfg = arm.cfg
    pos = arm.positions()
    servos = []
    for sid in SERVO_IDS:
        lo, hi = config.limits_for(cfg, sid)
        servos.append({
            "id": sid, "name": cfg["servo_names"].get(str(sid), f"servo {sid}"),
            "position": pos[sid], "degrees": degrees(pos[sid]), "limits": [lo, hi],
        })
    out = {
        "servos": servos,
        "battery_volts": arm.battery_voltage(),
        "poses": {name: sorted(int(k) for k in p) for name, p in cfg["poses"].items()},
        "calibrated": cfg["calibrated"],
        "gripper_empty_closed": cfg["gripper_empty_closed"],
        "tip": {**kin.tip(pos, kin.from_config(cfg)),
                "note": "estimated from the joint angles, about 1 cm off; arm frame, see move_tip"},
    }
    if _simulating():
        out["simulated"] = True
    if not cfg["calibrated"]:
        out["warning"] = ("Joint limits are conservative defaults, not measured. Ask the user to run "
                          "`xarm-agent calibrate`; until then keep moves small.")
    return out


def _grab_frame(cfg: dict, index: int):
    if _simulating():
        from . import sim
        arm = _get_arm()
        scene = getattr(arm, "sim_controller", None)
        return scene.frame(index) if hasattr(scene, "frame") else sim.synthetic_frame(arm.positions())
    return camera.grab_frame(index, backend=cfg["camera_backend"])


def _save_snapshot(data: bytes, label: str) -> str:
    label = re.sub(r"[^a-z0-9_-]+", "-", label.lower()).strip("-")[:40] or "snap"
    folder = config.home() / "snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{label}.jpg"
    path.write_bytes(data)
    for old in sorted(folder.glob("*.jpg"))[:-300]:      # keep the newest 300
        old.unlink(missing_ok=True)
    return str(path)


@mcp.tool()
@_friendly
async def arm_status() -> dict:
    """Current position (0-1000 units and degrees) and limits of every servo, battery/supply
    voltage, and the names of saved poses."""
    return await asyncio.to_thread(_with_arm, _status)


@mcp.tool()
@_friendly
async def move_servos(targets: dict[str, int], duration_ms: int = 1000) -> dict:
    """Move one or more servos at once to absolute positions.

    targets: servo id -> position in units 0-1000, e.g. {"6": 500, "4": 620}.
    duration_ms: how long the move should take. It is lengthened if a joint would move too fast.
    Returns what was commanded (after limit clamping), the final duration, notes, and the
    measured positions after the move finished."""
    return await asyncio.to_thread(_with_arm, lambda a: a.move(targets, duration_ms))


@mcp.tool()
@_friendly
async def move_servo(servo_id: int, position: int, duration_ms: int = 1000) -> dict:
    """Move a single servo (1-6) to an absolute position 0-1000."""
    return await asyncio.to_thread(_with_arm, lambda a: a.move({servo_id: position}, duration_ms))


@mcp.tool()
@_friendly
async def nudge_servo(servo_id: int, delta: int, duration_ms: int = 800) -> dict:
    """Move a servo relative to where it is now by `delta` units (positive or negative). Use small
    deltas (30-60) to learn which way a joint turns, then call `look`."""
    return await asyncio.to_thread(_with_arm, lambda a: a.nudge(servo_id, delta, duration_ms))


@mcp.tool()
@_friendly
async def move_tip(forward_cm: float, side_cm: float, height_cm: float, pitch_deg: float | None = None,
                   gripper: int | None = None, duration_ms: int = 1500, check_only: bool = False) -> dict:
    """Move the point between the fingertips to a place given in centimetres, in the arm's own frame
    (it does not depend on where any camera is):
      forward_cm  out from the base, in the direction the base points at its "forward" position
      side_cm     sideways; positive is the way the base turns for a HIGHER servo 6
      height_cm   up from the table (0 = fingertips touching it)
    pitch_deg: the gripper's angle, 0 = level, -90 = straight down. Leave it out for the reachable
    pitch closest to -70 (good for picking things up from above).
    gripper: optionally also set servo 1; it changes how far the fingertips reach.
    check_only: work out the joints without moving.
    Servo 2 (wrist roll) is not changed. The geometry is good to about 1 cm, so close in on a target
    in small steps and look. arm_status shows the current tip in the same frame."""
    def run(arm: Arm) -> dict:
        cfg = arm.cfg
        g = kin.from_config(cfg)
        pos = arm.positions()
        grip = pos[1] if gripper is None else int(gripper)
        limits = {i: config.limits_for(cfg, i) for i in (3, 4, 5, 6)}
        sol = kin.solve(forward_cm, side_cm, height_cm, grip, limits, pitch=pitch_deg, g=g)
        targets = dict(sol["joints"])
        if gripper is not None:
            targets[1] = grip
        out = {"pitch_deg": sol["pitch_deg"], "joints": targets}
        if check_only:
            return out
        result = arm.move(targets, duration_ms)
        result.update(out)
        result["tip_now"] = kin.tip(result["positions_after"], g)
        return result
    return await asyncio.to_thread(_with_arm, run)


@mcp.tool()
@_friendly
async def hold_position() -> dict:
    """Stop any movement right now by commanding every servo to stay where it currently is. Also
    stops a run_plan chunk after its current step."""
    plan.abort.set()
    pos = await asyncio.to_thread(_with_arm, lambda a: a.hold())
    return {"holding_at": pos}


@mcp.tool()
@_friendly
async def save_pose(name: str, servo_ids: list[int] | None = None) -> dict:
    """Remember the arm's current position under a name. By default all six servos are saved; pass
    servo_ids (e.g. [1]) to save only some, such as just the gripper for 'gripper_open'."""
    def run(arm: Arm) -> dict:
        key = _clean_pose_name(name)
        ids = list(servo_ids) if servo_ids else list(SERVO_IDS)
        bad = [i for i in ids if i not in SERVO_IDS]
        if bad:
            raise ArmError(f"Invalid servo ids {bad}; use 1-6.")
        pos = arm.positions()
        cfg = config.load()
        cfg["poses"][key] = {str(i): to_range(pos[i]) for i in ids}
        config.save(cfg)
        return {"saved": key, "positions": cfg["poses"][key]}
    return await asyncio.to_thread(_with_arm, run)


@mcp.tool()
@_friendly
async def list_poses() -> dict:
    """Names of saved poses and the servo positions each one stores."""
    return {"poses": config.load()["poses"]}


@mcp.tool()
@_friendly
async def go_to_pose(name: str, duration_ms: int = 2000) -> dict:
    """Move to a saved pose. Limits and the speed guard still apply."""
    def run(arm: Arm) -> dict:
        key = _clean_pose_name(name)
        poses = config.load()["poses"]
        if key not in poses:
            raise ArmError(f"No pose called '{key}'. Saved poses: {sorted(poses) or 'none'}.")
        result = arm.move(poses[key], duration_ms)
        result["pose"] = key
        return result
    return await asyncio.to_thread(_with_arm, run)


@mcp.tool()
@_friendly
async def look(camera_index: int | None = None, max_width: int = 1024, crop: list[float] | None = None,
               zoom: float = 1.0, grid: bool = False, save_as: str | None = None) -> list:
    """Take a picture with the camera. Use it to see the arm and the scene before and after moving.

    crop: [x0, y0, x1, y1] as fractions of the full frame (0,0 = top left, 1,1 = bottom right),
        e.g. [0.4, 0.5, 0.8, 0.9] to look closely at the lower middle. Most decisions are best made
        from a zoomed crop.
    zoom: extra magnification of the cropped area, 1-4.
    grid: draw labelled lines every 0.1 of the FULL frame. The labels stay full-frame coordinates
        in a crop, so you can read a position off the picture and pass it back as a new crop.
    save_as: a short label (e.g. "before_step3"). The picture is also saved on disk and its path is
        returned, so another agent can open it later.
    camera_index defaults to the configured camera."""
    cfg = config.load()
    idx = cfg["camera_index"] if camera_index is None else camera_index
    width = min(max(int(max_width), 320), 1920)
    box = camera.parse_crop(crop)                       # reject a bad crop before opening the camera
    frame = await asyncio.to_thread(_grab_frame, cfg, idx)
    data, info = camera.render_view(frame, box, zoom, grid, width)
    lines = [f"view: crop={info['crop']} zoom={info['zoom']} size={info['size']} full_frame={info['frame']}"
             + (" grid=every 0.1 of the full frame" if grid else "")]
    if save_as:
        lines.append(f"saved: {_save_snapshot(data, save_as)}")
    return [Image(data=data, format="jpeg"), "\n".join(lines)]


@mcp.tool()
@_friendly
async def recent_actions(n: int = 15) -> dict:
    """The last n actions taken with the arm and camera (moves, grasps, poses, plan chunks, looks),
    oldest first, from the session log. Read-only. Use it to see what has already happened, for
    example before re-planning after something went wrong."""
    return {"actions": await asyncio.to_thread(journal.recent, min(max(int(n), 1), 60))}


@mcp.tool()
@_friendly
async def dry_run_plan(steps: list[dict], from_positions: dict[str, int] | None = None) -> dict:
    """Check a plan WITHOUT moving the arm. Predicts each step's final joint targets (after limit
    clamping), its duration (after the speed guard), how far each joint travels, and flags
    problems: unknown poses, bad servo ids, clamped or very large moves, uncalibrated limits.

    steps: a list of objects, each with an "action":
      {"action": "move",  "targets": {"6": 520, "5": 400}, "duration_ms": 1500}
      {"action": "nudge", "servo_id": 4, "delta": -40, "duration_ms": 800}
      {"action": "pose",  "name": "home", "duration_ms": 2000}
      {"action": "grasp", "close_to": 620}
      {"action": "wait",  "ms": 500}
    Any step may also have "id", "expect" (what should be true afterwards, in plain words, for a
    verifier) and "note".
    from_positions: optional start positions (servo id -> position); defaults to the arm's current ones.
    Returns ok, errors, warnings, per-step predictions, the predicted end positions and total seconds."""
    cfg = config.load()
    partial = {int(k): int(v) for k, v in (from_positions or {}).items()}
    if set(partial) >= set(SERVO_IDS):
        return plan.check(steps, partial, cfg)
    return await asyncio.to_thread(_with_arm, lambda a: plan.check(steps, {**a.positions(), **partial}, cfg))


@mcp.tool()
@_friendly
async def run_plan(steps: list[dict], start_at: int = 0, max_steps: int | None = None,
                   snapshots: bool = False) -> dict:
    """Run a plan (same step format as dry_run_plan), at most `max_plan_chunk` steps per call
    (6 by default), so you can look and verify between chunks. The whole plan is checked first and
    nothing runs if it has errors. Running stops early if a step fails, a joint ends more than
    plan_tolerance units from its target (something may be blocking it), or hold_position is called.

    start_at: index of the first step to run. Continue with the returned next_index.
    snapshots: also save a full-frame picture before and after the chunk and return their file
        paths, so a verifier agent can compare them without the pictures passing through you.
    Returns the steps run (with measured positions), next_index, done, and why it stopped, if it did."""
    def run(arm: Arm) -> dict:
        if not _plan_lock.acquire(blocking=False):
            raise ArmError("Another plan chunk is already running. Call hold_position to stop it.")
        try:
            snaps: dict = {}

            def snap(tag: str) -> None:
                if not snapshots:
                    return
                try:
                    cfg = config.load()
                    data, _ = camera.render_view(_grab_frame(cfg, cfg["camera_index"]), max_width=1280)
                    snaps[tag] = _save_snapshot(data, f"chunk{start_at}-{tag}")
                except (RuntimeError, OSError) as exc:       # a camera problem must not abort the chunk
                    snaps[f"{tag}_error"] = str(exc)

            snap("before")
            result = plan.run(arm, steps, start_at, max_steps)
            snap("after")
            if snaps:
                result["snapshots"] = snaps
            return result
        finally:
            _plan_lock.release()
    return await asyncio.to_thread(_with_arm, run)


@mcp.tool()
@_friendly
async def grasp(close_to: int, servo_id: int = 1, step_units: int = 20, step_ms: int = 200) -> dict:
    """Close the gripper gently towards `close_to` (0-1000) in small steps and report whether
    something stopped it. If the gripper stalls it is commanded only slightly past where it stopped
    instead of crushing. `holding` is true when it stopped clearly short of the position it reaches
    on nothing (gripper_empty_closed, from measure_empty_grip), false when it closed freely, and
    null when that position has not been measured. Always confirm with `look`."""
    return await asyncio.to_thread(_with_arm, lambda a: a.grasp(close_to, servo_id, step_units, step_ms))


@mcp.tool()
@_friendly
async def measure_empty_grip(close_to: int, confirmed_empty: bool = False) -> dict:
    """Close the gripper on NOTHING and remember where it stops, so `grasp` can tell a held object
    from air. Ask the user to confirm nothing is between the fingers (and that nothing is being
    held), then call with confirmed_empty=true; it refuses otherwise, because measuring on an object
    would make every later grasp misjudge. Choose close_to a little beyond where the fingers touch
    each other, so the gripper stalls rather than reaching the target."""
    if not confirmed_empty:
        raise ArmError("Not run. Ask the user to confirm the gripper is empty and nothing is between the "
                       "fingers, then call again with confirmed_empty=true.")

    def run(arm: Arm) -> dict:
        res = arm.grasp(close_to)
        if res["stalled"]:
            cfg = config.load()
            cfg["gripper_empty_closed"] = res["stopped_at"]
            config.save(cfg)
            res["saved_gripper_empty_closed"] = res["stopped_at"]
        else:
            res["notes"].append("the gripper reached close_to without stopping, so nothing was saved; "
                                "try a larger close_to so the fingers close fully")
        return res
    return await asyncio.to_thread(_with_arm, run)


def run(http: bool = False, host: str = "127.0.0.1", port: int = 8765) -> None:
    if http:
        mcp.run("streamable-http", host=host, port=port)
    else:
        mcp.run("stdio")
