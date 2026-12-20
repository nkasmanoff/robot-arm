"""MCP server: lets an AI agent move the xArm 1S and look through a camera."""
from __future__ import annotations

import asyncio
import functools
import os
import threading

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import camera, config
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
"""

mcp = MCPServer("xarm1s", instructions=INSTRUCTIONS)


def _friendly(fn):
    """Report arm / camera / config problems to the agent with their real message.
    (The SDK hides the text of any exception that is not a ToolError.)"""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except (RuntimeError, OSError) as exc:   # ArmError, CameraError, bad config JSON, USB errors
            raise ToolError(str(exc)) from exc
    return wrapper

_state: dict = {"arm": None}
_state_lock = threading.Lock()


def _get_arm() -> Arm:
    with _state_lock:
        if _state["arm"] is None:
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
    }
    if not cfg["calibrated"]:
        out["warning"] = ("Joint limits are conservative defaults, not measured. Ask the user to run "
                          "`xarm-agent calibrate`; until then keep moves small.")
    return out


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
async def hold_position() -> dict:
    """Stop any movement right now by commanding every servo to stay where it currently is."""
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
async def look(camera_index: int | None = None, max_width: int = 1024) -> Image:
    """Take a picture with the camera and return it. Use it to see the arm and the scene
    before and after moving. camera_index defaults to the configured camera."""
    cfg = config.load()
    idx = cfg["camera_index"] if camera_index is None else camera_index
    width = min(max(int(max_width), 320), 1920)
    data = await asyncio.to_thread(camera.capture_jpeg, idx, width, backend=cfg["camera_backend"])
    return Image(data=data, format="jpeg")


def run(http: bool = False, host: str = "127.0.0.1", port: int = 8765) -> None:
    if http:
        mcp.run("streamable-http", host=host, port=port)
    else:
        mcp.run("stdio")
