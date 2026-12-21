"""Settings, joint limits and saved poses.

Stored as JSON in ~/.xarm_agent/config.json (override the folder with the
XARM_AGENT_HOME environment variable). Missing keys fall back to DEFAULTS.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("XARM_AGENT_HOME") or Path.home() / ".xarm_agent")


def config_path() -> Path:
    return home() / "config.json"


DEFAULTS: dict = {
    "camera_index": 0,
    # "auto" = Pi camera module (picamera2) on Linux if one is found, else OpenCV.
    # Or "opencv" / "picamera2".
    "camera_backend": "auto",
    # "auto" = USB if plugged in, otherwise the saved Bluetooth arm. Or "usb" / "bluetooth".
    "connection": "auto",
    # Set by `xarm-agent bluetooth`. Nothing is connected to over Bluetooth without it.
    "ble_address": None,
    # Speed guard: a move is stretched so no servo exceeds this (units/s).
    # 1000 units = 240 degrees, so 400 is roughly 96 degrees per second.
    "max_speed_units_per_s": 400,
    "min_duration_ms": 300,
    # False until `xarm-agent calibrate` has recorded real joint limits.
    "calibrated": False,
    # Where the gripper stops when it closes on nothing. Set by the measure_empty_grip tool;
    # it lets `grasp` tell "holding something" from "closed on air".
    "gripper_empty_closed": None,
    # Planning: run_plan stops when a servo ends further than this from its target.
    "plan_tolerance": 40,
    # dry_run_plan warns when one servo travels further than this in a single step.
    "big_jump_units": 250,
    # Most steps run_plan executes per call, so the agent checks in between chunks.
    "max_plan_chunk": 6,
    # Conservative until calibrated. Positions are 0-1000.
    "limits": {str(i): [150, 850] for i in range(1, 7)},
    # Labels for the agent. Hiwonder's parts list confirms 1 = gripper and 6 = base
    # end of the chain; the names for 2-5 follow chain order and are unverified.
    "servo_names": {
        "1": "gripper",
        "2": "wrist roll (rotates the gripper)",
        "3": "wrist pitch",
        "4": "elbow",
        "5": "shoulder",
        "6": "base rotation",
    },
    # name -> {"servo id": position}
    "poses": {},
}


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    path = config_path()
    if path.exists():
        try:
            saved = json.loads(path.read_text())
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{path} is not valid JSON ({exc}). Fix or delete it.") from exc
        for key, value in saved.items():
            if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                cfg[key].update(value)
            else:
                cfg[key] = value
    env_cam = os.environ.get("XARM_CAMERA_INDEX")
    if env_cam not in (None, ""):
        cfg["camera_index"] = int(env_cam)
    env_backend = os.environ.get("XARM_CAMERA_BACKEND")
    if env_backend not in (None, ""):
        cfg["camera_backend"] = env_backend
    return cfg


def save(cfg: dict) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def limits_for(cfg: dict, servo_id: int) -> tuple[int, int]:
    lo, hi = cfg["limits"][str(servo_id)]
    return int(lo), int(hi)
