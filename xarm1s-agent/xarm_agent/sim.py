"""A simulated arm and camera, for rehearsing agent workflows without hardware.

`xarm-agent serve --simulate` runs the same MCP server against this: servos reach their
targets instantly, the gripper (servo 1) can be blocked by a pretend object, and `look`
returns a drawn side view that follows the joint positions. Nothing here talks to USB,
Bluetooth or a camera. Settings and poses go to ~/.xarm_agent_sim, not your real config.

The pretend gripper closes towards HIGHER numbers. Set XARM_SIM_OBJECT=600 to put an object
that stops it at 600 (it stops at 623 when closing on nothing).
Set XARM_SIM_SCENE=pen or nespresso for a task scene. Every scene exports the standard
agent-facing task bundle defined in sim_task.py.
"""
from __future__ import annotations

import math
import os
import struct
import time

from .arm import Arm, HidTransport
from .sim_task import make_task_bundle

EMPTY_CLOSED = 623


class SimController:
    def __init__(self, positions=None, object_at: int | None = None, battery_mv: int = 7600):
        self.positions = dict(positions or {1: 300, 2: 500, 3: 500, 4: 500, 5: 500, 6: 500})
        self.object_at = object_at
        self.battery_mv = battery_mv
        self.inbox: list[bytes] = []
        self.moves: list[tuple[dict, int]] = []
        self.trace: list[dict] = []
        self.events: list[str] = []

    def _reply(self, cmd: int, params: bytes) -> None:
        self.inbox.append((bytes([0x55, 0x55, len(params) + 2, cmd]) + params).ljust(64, b"\x00"))

    def handle(self, packet: bytes) -> None:
        length, cmd = packet[2], packet[3]
        params = packet[4:2 + length]
        if cmd == 0x03:
            count = params[0]
            moved = {}
            for i in range(count):
                sid, pos = struct.unpack_from("<BH", params, 3 + 3 * i)
                if sid == 1:                    # the gripper cannot pass a blocking object
                    pos = min(pos, self.object_at if self.object_at is not None else EMPTY_CLOSED)
                moved[sid] = pos
                self.positions[sid] = pos
            duration_ms = struct.unpack_from("<H", params, 1)[0]
            self.moves.append((moved, duration_ms))
            self.trace.append({"index": len(self.trace), "action": "move",
                               "arguments": {"targets": moved, "duration_ms": duration_ms},
                               "positions_after": dict(self.positions), "state_after": {"status": "ready"},
                               "new_events": []})
        elif cmd == 0x15:
            ids = list(params[1:1 + params[0]])
            self._reply(0x15, bytes([len(ids)]) + b"".join(struct.pack("<Bh", i, self.positions[i]) for i in ids))
        elif cmd == 0x0F:
            self._reply(0x0F, struct.pack("<H", self.battery_mv))

    def task_bundle(self):
        """A baseline bundle even for the low-level synthetic arm; task scenes must enrich it."""
        step = {"id": "checked_move", "goal": "Exercise the normal movement and inspection workflow",
                "preconditions": ["Simulation is enabled"], "action_strategy": "Command a small move and inspect its result",
                "success_evidence": ["Measured positions match the command"], "failure_evidence": ["Position readback differs"],
                "recovery": "Stop, inspect, and revise the command", "abort_if": ["Any real hardware is unexpectedly present"]}
        return make_task_bundle(
            "default", "Exercise an arm controller without physical hardware", [step],
            [{"failure": "movement_mismatch", "evidence": ["Unexpected positions"], "recovery": "Stop and inspect"}],
            {"units": "servo units", "model": "instant low-level controller, no calibrated geometry"})

    def truth(self):
        return {"schema_version": 1, "scene": "default", "positions": self.positions,
                "events": self.events, "task_bundle": self.task_bundle()}


class _Device:
    def __init__(self, controller: SimController):
        self.c = controller

    def open_path(self, path):
        pass

    def write(self, data):
        self.c.handle(bytes(data)[1:])
        return len(data)

    def read(self, size, timeout_ms=0):
        return list(self.c.inbox.pop(0)[:size]) if self.c.inbox else []

    def error(self):
        return ""

    def close(self):
        pass


class SimHid:
    """Stands in for the `hid` module."""

    def __init__(self, controller: SimController):
        self.controller = controller

    def enumerate(self, vid=0, pid=0):
        return [{"vendor_id": 0x0483, "product_id": 0x5750, "path": b"sim", "serial_number": "SIM",
                 "manufacturer_string": "simulator", "product_string": "xArm 1S (simulated)"}]

    def device(self):
        return _Device(self.controller)


def make_arm(cfg: dict | None = None) -> Arm:
    object_at = os.environ.get("XARM_SIM_OBJECT")
    scene = os.environ.get("XARM_SIM_SCENE", "default").lower()
    if scene == "pen":
        from .sim_pen import PenController
        controller = PenController()
    elif scene == "nespresso":
        from .sim_nespresso import NespressoController
        controller = NespressoController()
    elif scene == "default":
        controller = SimController(object_at=int(object_at) if object_at else None)
    else:
        raise ValueError(f"Unknown XARM_SIM_SCENE {scene!r}; choose default, pen, or nespresso")
    transport = HidTransport(hid_module=SimHid(controller))
    transport.open()
    arm = Arm(transport, cfg, sleep=lambda s: time.sleep(min(s, 0.02)))
    arm.sim_controller = controller
    return arm


def synthetic_frame(positions: dict[int, int], size=(1280, 720)):
    """A drawn side view: table, a white 'charger', a bowl, and the arm as three links whose
    angles follow servos 5, 4 and 3. Only meant to exercise look / crop / grid, not to be accurate."""
    import cv2
    import numpy as np

    w, h = size
    img = np.full((h, w, 3), (92, 84, 78), np.uint8)
    cv2.rectangle(img, (0, int(h * 0.78)), (w, h), (60, 90, 120), -1)               # table
    cv2.rectangle(img, (int(w * 0.66), int(h * 0.74)), (int(w * 0.72), int(h * 0.78)), (240, 240, 240), -1)
    cv2.ellipse(img, (int(w * 0.84), int(h * 0.78)), (70, 26), 0, 0, 180, (60, 60, 200), -1)
    x, y = int(w * 0.25) + (positions[6] - 500) // 2, int(h * 0.78)                 # base rotation slides the arm
    cv2.rectangle(img, (x - 40, y - 20), (x + 40, y), (50, 50, 50), -1)             # base
    angle = -90.0
    for sid, length in ((5, 150), (4, 140), (3, 80)):
        angle += (positions[sid] - 500) * 0.24
        nx, ny = x + int(length * math.cos(math.radians(angle))), y + int(length * math.sin(math.radians(angle)))
        cv2.line(img, (x, y), (nx, ny), (40, 180, 240), 14)
        cv2.circle(img, (nx, ny), 10, (20, 20, 20), -1)
        x, y = nx, ny
    cv2.circle(img, (x, y), 14 if positions[1] < 450 else 7, (60, 220, 90), -1)     # gripper opening
    cv2.putText(img, "SIMULATED CAMERA", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA)
    return img
