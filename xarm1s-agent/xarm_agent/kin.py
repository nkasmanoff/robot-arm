"""Arm geometry: joint positions <-> where the fingertips are, in centimetres in the arm's own frame.

The numbers were fitted to side-camera pictures of the real arm on 2026-12-21 and are good to about
1 cm. They do not depend on where a camera is. Override any of them with the "kinematics" setting.

Frame (cm), fixed to the arm's base, origin on the table under the shoulder pivot:
  forward  the direction the arm reaches when servo 6 = base_forward
  side     sideways, positive the way the base turns for a HIGHER servo 6
  height   up from the table
Vectors below are (forward, height, side). "Tip" is the point between the two fingertips.
Pitch is the gripper's angle from horizontal in degrees: 0 = level, -90 = pointing straight down.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace

from .arm import ArmError


@dataclass(frozen=True)
class Geometry:
    shoulder_h: float = 7.54      # shoulder pivot above the table
    l1: float = 10.0              # shoulder -> elbow
    l2: float = 9.18              # elbow -> wrist
    c5: float = 360               # servo 5 with the upper arm vertical
    c4: float = 456               # servo 4 with the forearm in line with the upper arm
    c3: float = 465               # servo 3 with the gripper in line with the forearm
    c2: float = 525               # servo 2 with the jaws opening in the vertical reach plane
    base_forward: float = 474     # servo 6 pointing "forward"
    unit_deg: float = 0.24        # degrees per servo unit


DEFAULT = Geometry()
# wrist pivot -> fingertips (cm), and the gap between fingertip centres (cm), by gripper position
_LENGTH = [(250, 13.43), (313, 13.96), (440, 16.64), (600, 17.91)]
_GAP = [(250, 7.84), (313, 7.09), (440, 4.40), (593, 2.01), (623, 1.04)]


def from_config(cfg: dict) -> Geometry:
    extra = cfg.get("kinematics") or {}
    names = {f.name for f in fields(Geometry)}
    return replace(DEFAULT, **{k: float(v) for k, v in extra.items() if k in names})


def _interp(v, pts):
    if v <= pts[0][0]:
        return pts[0][1]
    for (a, fa), (b, fb) in zip(pts, pts[1:]):
        if v <= b:
            return fa + (fb - fa) * (v - a) / (b - a)
    return pts[-1][1]


def _add(a, b, k=1.0):
    return tuple(p + k * q for p, q in zip(a, b))


def finger_length(gripper: float) -> float:
    return _interp(gripper, _LENGTH)


def chain(p: dict, g: Geometry = DEFAULT) -> dict:
    """Joint positions (servo id -> units) -> joint points, gripper axes and fingertips."""
    u = g.unit_deg
    a1 = math.radians(90 - u * (p[5] - g.c5))
    a2 = a1 + math.radians(u * (p[4] - g.c4))
    a3 = a2 - math.radians(u * (p[3] - g.c3))
    yaw = math.radians(u * (p[6] - g.base_forward))

    def plane(r, h):
        return (r * math.cos(yaw), h, r * math.sin(yaw))
    elbow = (g.l1 * math.cos(a1), g.shoulder_h + g.l1 * math.sin(a1))
    wrist = (elbow[0] + g.l2 * math.cos(a2), elbow[1] + g.l2 * math.sin(a2))
    axis = plane(math.cos(a3), math.sin(a3))
    up = plane(-math.sin(a3), math.cos(a3))
    side = (-math.sin(yaw), 0.0, math.cos(yaw))
    roll = math.radians(u * (p[2] - g.c2))
    normal = tuple(math.cos(roll) * s + math.sin(roll) * v for s, v in zip(side, up))
    jaw = tuple(-math.sin(roll) * s + math.cos(roll) * v for s, v in zip(side, up))
    w = plane(*wrist)
    mid = _add(w, axis, finger_length(p[1]))
    gap = _interp(p[1], _GAP)
    return {"shoulder": (0.0, g.shoulder_h, 0.0), "elbow": plane(*elbow), "wrist": w, "axis": axis,
            "normal": normal, "jaw": jaw, "mid": mid, "gap": gap, "pitch": math.degrees(a3),
            "yaw": math.degrees(yaw), "tips": (_add(mid, jaw, gap / 2), _add(mid, jaw, -gap / 2))}


def tip(p: dict, g: Geometry = DEFAULT) -> dict:
    c = chain(p, g)
    f, h, s = c["mid"]
    return {"forward_cm": round(f, 1), "side_cm": round(s, 1), "height_cm": round(h, 1),
            "pitch_deg": round(c["pitch"]), "lowest_fingertip_cm": round(min(t[1] for t in c["tips"]), 1)}


def _solve_pitch(forward, side, height, pitch, gripper, g):
    u = g.unit_deg
    r, yaw = math.hypot(forward, side), math.degrees(math.atan2(side, forward))
    a3 = math.radians(pitch)
    length = finger_length(gripper)
    wx, wy = r - length * math.cos(a3), height - g.shoulder_h - length * math.sin(a3)
    d = math.hypot(wx, wy)
    if not abs(g.l1 - g.l2) < d < g.l1 + g.l2:
        return None
    a1 = math.atan2(wy, wx) + math.acos((g.l1 ** 2 + d * d - g.l2 ** 2) / (2 * g.l1 * d))
    a2 = math.atan2(wy - g.l1 * math.sin(a1), wx - g.l1 * math.cos(a1))
    a1, a2 = math.degrees(a1), math.degrees(a2)
    return {6: round(g.base_forward + yaw / u), 5: round(g.c5 + (90 - a1) / u),
            4: round(g.c4 + (a2 - a1) / u), 3: round(g.c3 + (a2 - pitch) / u)}


def solve(forward: float, side: float, height: float, gripper: float, limits: dict,
          pitch: float | None = None, prefer: float = -70, g: Geometry = DEFAULT) -> dict:
    """Joint targets (servos 3-6) that put the tip at a point. With `pitch`, only that pitch is
    tried (within 2 degrees); without it, the reachable pitch closest to `prefer`. Raises ArmError
    saying what is reachable when nothing fits."""
    def ok(sol):
        return sol and all(limits[i][0] <= sol[i] <= limits[i][1] for i in (3, 4, 5, 6))
    pitches = range(-95, 31)
    reachable = [a for a in pitches if ok(_solve_pitch(forward, side, height, a, gripper, g))]
    if pitch is not None:
        near = [a for a in reachable if abs(a - pitch) <= 2]
        if near:
            best = min(near, key=lambda a: abs(a - pitch))
            sol = _solve_pitch(forward, side, height, best, gripper, g)
            return {"joints": sol, "pitch_deg": best}
        want = f"pitch {pitch:g}"
    elif reachable:
        best = min(reachable, key=lambda a: abs(a - prefer))
        return {"joints": _solve_pitch(forward, side, height, best, gripper, g), "pitch_deg": best}
    else:
        want = "any pitch"
    if reachable:
        raise ArmError(f"forward {forward:g}, side {side:g}, height {height:g} cm is not reachable at {want}; "
                       f"pitches that reach it: {reachable[0]} to {reachable[-1]} degrees.")
    r = math.hypot(forward, side)
    raise ArmError(f"forward {forward:g}, side {side:g}, height {height:g} cm is out of reach at any pitch "
                   f"within the joint limits (it is {r:.1f} cm out from the base). Try a nearer or higher point.")
