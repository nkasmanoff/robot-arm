"""Simulated "pick up the highlighter and draw on the paper" scene.

Turn it on with XARM_SIM_SCENE=pen and `xarm-agent serve --simulate`. The arm geometry was fitted
to side-camera pictures of the real arm on 2026-12-21 (kin.py). It models what went wrong that day:
a round pen that rolls away when the grasp is too high, fingers that hit the table, a pen that sags
forward in the grip when lifted, and ink only where the nib touches the paper. Friction, slip,
servo lag and paper drag are NOT modelled, so a success here is a rehearsal, not proof.

Options (environment):
  XARM_SIM_PEN="dx,dside,turn"  move the pen (cm, cm, degrees)
  XARM_SIM_CAMERAS="side,top"   cameras, by camera_index in order: presets side, front, top, corner,
                                or "x,y,z>tx,ty,tz@fov" (camera and aim point in the arm frame, cm)
  XARM_SIM_ERROR=0              make the simulated arm match kin.py exactly (default: about 1 cm off,
                                as the real arm is)
  XARM_SIM_LOG=<file>           write the ground truth (held, ink, events) as JSON after every move

World coordinates are the arm frame of kin.py, in cm, as (forward, height, side).
"""
from __future__ import annotations

import json
import math
import os
import struct

from . import kin
from .sim import SimController
from .sim_task import make_task_bundle, record_trace

PEN_LEN, PEN_R = 11.94, 0.86
HOLD_AT = 610                                   # the pen stops the gripper here
PAPER = [(13.3, -0.7), (25.3, 12.5), (49.5, -4.1), (38.1, -21.6)]       # (forward, side) corners
START = {1: 454, 2: 153, 3: 740, 4: 200, 5: 302, 6: 493}
# What the real arm is like compared with kin.DEFAULT: a guess at a typical 1 cm disagreement.
WITH_ERROR = kin.Geometry(shoulder_h=7.99, l2=9.04, base_forward=479, c3=459)
TASK = make_task_bundle(
    "pen", "Pick up the highlighter and draw on the paper",
    [
        {"id": "pick_pen", "goal": "Hold the pen securely", "preconditions": ["Pen and fingertips are visible"],
         "action_strategy": "Align jaws across the pen, descend, grasp, and lift",
         "success_evidence": ["Pen moves with gripper and remains held"],
         "failure_evidence": ["Pen rolls away", "Gripper hits the table"],
         "recovery": "Reopen, relocate the pen, and correct depth or jaw alignment",
         "abort_if": ["Fingers or pen are blocked by table"]},
        {"id": "draw", "goal": "Make ink only on the paper", "preconditions": ["Pen is visibly held"],
         "action_strategy": "Stand pen upright, locate its shadow, touch paper, then make small moves",
         "success_evidence": ["Visible ink stroke lies on paper"],
         "failure_evidence": ["No ink", "Pen or fingers become blocked"],
         "recovery": "Raise slightly, verify nib orientation and contact, and retry",
         "abort_if": ["Pen slips", "Nib is outside paper near an obstacle"]},
        {"id": "verify", "goal": "Verify the result visually", "preconditions": ["Drawing motion has stopped"],
         "action_strategy": "Lift, keep holding the pen, and inspect the paper",
         "success_evidence": ["Final picture confirms stroke and held pen"],
         "failure_evidence": ["Pen dropped", "Stroke absent"],
         "recovery": "Report the observed result; do not infer success from servo readback",
         "abort_if": ["Final scene cannot be seen"]},
    ],
    [{"failure": "pen_rolled", "evidence": ["Grasp event reports rolling"],
      "recovery": "Find the new pen location, lower the grasp, and align across it"},
     {"failure": "table_collision", "evidence": ["Movement stops above target"],
      "recovery": "Raise and re-evaluate before another approach"}],
    {"units": "cm", "pen_length": PEN_LEN, "pen_radius": PEN_R,
     "paper_forward_side_corners": PAPER, "warning": "Approximate fitted geometry, not calibrated trajectory data"})
CAMERAS = {
    "side": ((26.0, 30.0, -68.0), (21.0, 8.0, 2.0), 58.0),       # like the real camera on 2026-12-21
    "front": ((82.0, 32.0, 10.0), (17.0, 9.0, 0.0), 58.0),       # facing the arm across the paper
    "top": ((24.0, 72.0, -14.0), (24.0, 0.0, -1.0), 62.0),       # high, looking almost straight down
    "corner": ((64.0, 38.0, -50.0), (18.0, 8.0, 1.0), 58.0),
}


def _add(a, b, k=1.0):
    return tuple(p + k * q for p, q in zip(a, b))


def _dot(a, b):
    return sum(p * q for p, q in zip(a, b))


def _unit(a):
    n = math.sqrt(_dot(a, a))
    return tuple(v / n for v in a)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _inside(pt, poly):
    hit = False
    for (x1, z1), (x2, z2) in zip(poly, poly[1:] + poly[:1]):
        if (z1 > pt[1]) != (z2 > pt[1]) and pt[0] < (x2 - x1) * (pt[1] - z1) / (z2 - z1) + x1:
            hit = not hit
    return hit


def parse_cameras(spec: str | None) -> list[tuple[str, tuple]]:
    out = []
    for item in (spec or "side").split(";" if ">" in (spec or "") else ","):
        item = item.strip()
        if item in CAMERAS:
            out.append((item, CAMERAS[item]))
            continue
        try:
            where, rest = item.split(">")
            aim, fov = rest.split("@")
            pos = tuple(float(v) for v in where.split(","))
            target = tuple(float(v) for v in aim.split(","))
            assert len(pos) == 3 and len(target) == 3
            out.append((item, (pos, target, float(fov))))
        except (ValueError, AssertionError):
            raise RuntimeError(f"XARM_SIM_CAMERAS entry {item!r} is not a preset ({', '.join(CAMERAS)}) "
                               "or 'x,y,z>tx,ty,tz@fov'") from None
    return out


class Camera:
    def __init__(self, pos, target, hfov, size=(1280, 720)):
        self.pos, self.w, self.h = pos, *size
        self.fwd = _unit(_add(target, pos, -1))
        self.right = _unit(_cross((0.0, 1.0, 0.0), self.fwd))
        self.up = _cross(self.fwd, self.right)
        self.f = (self.w / 2) / math.tan(math.radians(hfov) / 2)

    def cam(self, p):
        d = _add(p, self.pos, -1)
        return (_dot(d, self.right), _dot(d, self.up), _dot(d, self.fwd))

    def px(self, c):
        return (int(round(self.w / 2 + self.f * c[0] / c[2])), int(round(self.h / 2 - self.f * c[1] / c[2])))

    def clip(self, pts, near=1.0, closed=True):
        """Camera coordinates of a polygon (or a line) cut off in front of the camera."""
        cs = [self.cam(p) for p in pts]
        out = []
        pairs = list(zip(cs, cs[1:] + cs[:1])) if closed else list(zip(cs, cs[1:]))
        for a, b in pairs:
            if a[2] >= near:
                out.append(a)
            if (a[2] >= near) != (b[2] >= near):
                t = (near - a[2]) / (b[2] - a[2])
                out.append(tuple(p + t * (q - p) for p, q in zip(a, b)))
        if not closed and cs and cs[-1][2] >= near:
            out.append(cs[-1])
        return out

    def width(self, p, cm):
        z = self.cam(p)[2]
        return max(1, int(round(self.f * cm / max(z, 1.0))))


class PenController(SimController):
    """A SimController whose moves happen in small steps against a table, a pen and a sheet of paper."""

    def __init__(self):
        super().__init__(positions=START, battery_mv=7850)
        self.geom = kin.DEFAULT if os.environ.get("XARM_SIM_ERROR") == "0" else WITH_ERROR
        dx, dz, turn = (float(v) for v in (os.environ.get("XARM_SIM_PEN") or "0,0,0").split(","))
        cx, cz, heading = 18.73 + dx, -0.15 + dz, math.radians(72 + turn)
        half = (math.cos(heading) * PEN_LEN / 2, math.sin(heading) * PEN_LEN / 2)
        self.pen = {"butt": (cx - half[0], PEN_R, cz - half[1]), "nib": (cx + half[0], PEN_R, cz + half[1])}
        self.cameras = parse_cameras(os.environ.get("XARM_SIM_CAMERAS"))
        self.held = None                 # {"s": cm butt->grip, "sign": +-1, "pivot": radians}
        self.ink: list = []              # strokes: lists of (forward, side)
        self.trace: list[dict] = []
        self._drawing = False

    def pose(self, p):
        return kin.chain(p, self.geom)

    # --- movement ---------------------------------------------------------
    def handle(self, packet: bytes) -> None:
        if packet[3] != 0x03:
            return super().handle(packet)
        before = dict(self.positions)
        super().handle(packet)
        goal, self.positions = dict(self.positions), dict(before)
        steps = max(1, max(abs(goal[i] - before[i]) for i in goal) // 2)
        for n in range(1, steps + 1):
            trial = {i: round(before[i] + (goal[i] - before[i]) * n / steps) for i in goal}
            if not self._step(trial):
                break
        duration_ms = struct.unpack_from("<H", packet, 5)[0]
        record_trace(self, "move", {"targets": goal, "duration_ms": duration_ms})
        self._log()

    def _event(self, text):
        if not self.events or self.events[-1] != text:
            self.events.append(text)

    def _step(self, trial) -> bool:
        old, new = self.pose(self.positions), self.pose(trial)
        if self.held:
            trial[1] = min(trial[1], HOLD_AT)
            if trial[1] < HOLD_AT - 40:
                self._drop()
            else:
                return self._step_held(old, new, trial)
        low = min(t[1] for t in new["tips"])
        if low < -0.37 and low < min(t[1] for t in old["tips"]):
            self._event("fingers hit the table")
            return False
        closing = trial[1] > self.positions[1]
        self.positions = trial
        if closing:
            self._try_grasp(new)
        return True

    def _try_grasp(self, g):
        """When the fingers have closed to about the pen's thickness, decide what happened."""
        if not HOLD_AT - 25 <= self.positions[1] <= HOLD_AT:
            return
        butt, nib = self.pen["butt"], self.pen["nib"]
        d = tuple((n - b) / PEN_LEN for b, n in zip(butt, nib))
        rel = _add(g["mid"], butt, -1)
        s = rel[0] * d[0] + rel[2] * d[2]
        off = _add(rel, d, -s)
        miss = math.hypot(off[0], off[2])
        if not 0.6 < s < PEN_LEN - 0.6 or miss > 2.24 or g["mid"][1] > 4.5:
            return                                             # nowhere near the pen
        across = abs(_dot(g["jaw"], d))
        highest = max(t[1] for t in g["tips"])
        if across > .5:
            self._event("grasp failed: jaws closed along the pen, not across it")
        elif highest > 1.42 or miss > 1.49:
            sideways = _unit((off[0], 0.0, off[2])) if miss > 0.05 else _unit((-d[2], 0.0, d[0]))
            for end in self.pen:                                # rolls away from the fingers
                self.pen[end] = _add(self.pen[end], sideways, 0.9)
            self._event("grasp failed: a finger rode over the pen and it rolled about 1 cm")
        else:
            sign = 1 if _dot(g["normal"], d) >= 0 else -1
            self.held = {"s": s, "sign": sign, "pivot": 0.0}
            self.positions[1] = HOLD_AT
            self._event(f"pen gripped {s:.1f} cm from the butt")
            self._place(g)

    def _place(self, g):
        h = self.held
        c, k = math.cos(h["pivot"]) * h["sign"], math.sin(h["pivot"])
        d = tuple(c * n + k * a for n, a in zip(g["normal"], g["axis"]))
        self.pen = {"butt": _add(g["mid"], d, -h["s"]), "nib": _add(g["mid"], d, PEN_LEN - h["s"])}

    def _step_held(self, old, new, trial) -> bool:
        h = self.held
        full = math.radians(40 if h["s"] < PEN_LEN * .45 else 5)
        if h["pivot"] < full and new["mid"][1] > 4.5:          # sags forward as it clears the table
            started, sag = h["pivot"] > 0, h["pivot"]
            while h["pivot"] < full:
                h["pivot"] = min(full, sag + math.radians(2))
                self._place(new)
                if self.pen["nib"][1] < 0.15:                   # the table props the nib up: no further yet
                    h["pivot"] = sag
                    break
                sag = h["pivot"]
            if sag and not started:
                self._event("pen pivoted forward in the grip while lifting")
            self._place(old)
        before = dict(self.pen)
        self._place(new)
        low = min(self.pen["nib"][1], self.pen["butt"][1])
        if (low < -0.67 and low < min(before["nib"][1], before["butt"][1])) or min(t[1] for t in new["tips"]) < -0.6:
            self.pen = before
            self._event("pressed too hard: the pen or fingers are blocked by the table")
            return False
        self.positions = trial
        nib = (self.pen["nib"][0], self.pen["nib"][2])
        if h["pivot"] and self.pen["nib"][1] <= 0.11 and _inside(nib, PAPER):
            if not self._drawing:
                self.ink.append([])
                self._event("nib touched the paper")
            self.ink[-1].append(nib)
            self._drawing = True
        else:
            if self._drawing:
                self._event("nib left the paper")
            self._drawing = False
        return True

    def _drop(self):
        b, n = self.pen["butt"], self.pen["nib"]
        flat = math.hypot(n[0] - b[0], n[2] - b[2])
        d = ((n[0] - b[0]) / flat, 0.0, (n[2] - b[2]) / flat) if flat > 0.4 else (0.0, 0.0, 1.0)
        c = tuple((p + q) / 2 for p, q in zip(b, n))
        c = (c[0], PEN_R, c[2])
        self.pen = {"butt": _add(c, d, -PEN_LEN / 2), "nib": _add(c, d, PEN_LEN / 2)}
        self.held, self._drawing = None, False
        self._event("pen released")

    def truth(self) -> dict:
        cm = [sum(math.dist(a, b) for a, b in zip(s, s[1:])) for s in self.ink]
        return {"held": bool(self.held), "nib_height_cm": round(self.pen["nib"][1], 2),
                "ink_strokes_cm": [round(c, 1) for c in cm], "ink_total_cm": round(sum(cm), 1),
                "ink": [[(round(x, 1), round(z, 1)) for x, z in s] for s in self.ink],
                "positions": self.positions, "events": self.events,
                "cameras": [name for name, _ in self.cameras], "task_bundle": self.task_bundle()}

    def task_bundle(self):
        return TASK

    def _log(self):
        path = os.environ.get("XARM_SIM_LOG")
        if path:
            with open(path, "w") as fh:
                json.dump(self.truth(), fh)

    # --- pictures ---------------------------------------------------------
    def frame(self, index: int = 0, size=(1280, 720)):
        import cv2
        import numpy as np
        if not 0 <= index < len(self.cameras):
            names = ", ".join(f"{i} = {n}" for i, (n, _) in enumerate(self.cameras))
            raise RuntimeError(f"Camera {index} is not connected. Simulated cameras: {names}.")
        cam = Camera(*self.cameras[index][1], size=size)
        img = np.full((size[1], size[0], 3), (150, 146, 142), np.uint8)

        def poly(pts, color):
            cs = cam.clip(pts)
            if len(cs) >= 3:
                cv2.fillPoly(img, [np.array([cam.px(c) for c in cs])], color, cv2.LINE_AA)

        def line(a, b, color, cm):
            cs = cam.clip([a, b], closed=False)
            if len(cs) == 2:
                mid = tuple((p + q) / 2 for p, q in zip(a, b))
                cv2.line(img, cam.px(cs[0]), cam.px(cs[1]), color, cam.width(mid, cm), cv2.LINE_AA)

        def dot(p, color, cm):
            c = cam.cam(p)
            if c[2] > 1:
                cv2.circle(img, cam.px(c), cam.width(p, cm), color, -1, cv2.LINE_AA)

        def ground(f, s):
            return (f, 0.0, s)
        poly([ground(-30, -45), ground(95, -45), ground(95, 75), ground(-30, 75)], (92, 128, 160))
        poly([ground(f, s) for f, s in PAPER], (245, 243, 240))
        for stroke in self.ink:
            for a, b in zip(stroke, stroke[1:]):
                line(ground(*a), ground(*b), (90, 215, 110), 0.45)
        g = self.pose(self.positions)
        butt, nib = self.pen["butt"], self.pen["nib"]
        # shadows straight below everything that hangs over the table: they meet it at contact
        line(ground(butt[0], butt[2]), ground(nib[0], nib[2]), (118, 123, 128), 0.7)
        for t in g["tips"]:
            dot(ground(t[0], t[2]), (110, 115, 120), 0.45)
        parts = []                                             # (depth, draw)

        def solid(points, draw):
            parts.append((sum(cam.cam(p)[2] for p in points) / len(points), draw))

        corners = [(f, h, s) for f in (-4.5, 4.5) for h in (0.0, 5.0) for s in (-4.5, 4.5)]

        def draw_base():
            cs = [c for c in (cam.cam(p) for p in corners) if c[2] > 1]
            if len(cs) >= 3:
                hull = cv2.convexHull(np.array([cam.px(c) for c in cs]))
                cv2.fillConvexPoly(img, hull, (120, 110, 30), cv2.LINE_AA)
        solid(corners, draw_base)
        for a, b in (("shoulder", "elbow"), ("elbow", "wrist")):
            solid([g[a], g[b]], lambda a=a, b=b: line(g[a], g[b], (190, 170, 30), 1.8))
        palm = _add(g["wrist"], g["axis"], 7.1)
        solid([g["wrist"], palm], lambda: line(g["wrist"], palm, (190, 170, 30), 2.0))
        for t, sgn in zip(g["tips"], (1, -1)):
            knuckle = _add(_add(palm, g["axis"], 2.6), g["jaw"], sgn * (g["gap"] / 2 + 0.75))
            solid([palm, knuckle, t], lambda k=knuckle, t=t: (line(palm, k, (45, 45, 45), 0.75),
                                                                line(k, t, (45, 45, 45), 0.75),
                                                                dot(t, (15, 15, 15), 0.5)))
        for j in ("shoulder", "elbow", "wrist"):
            solid([g[j]], lambda j=j: dot(g[j], (230, 230, 230), 0.5))
        d = tuple((n - b) / PEN_LEN for b, n in zip(butt, nib))
        body = _add(nib, d, -1.3)
        solid([butt, nib], lambda: (line(butt, body, (70, 200, 60), 2 * PEN_R),
                                    line(body, nib, (40, 120, 30), 0.6),
                                    dot(butt, (150, 240, 150), PEN_R * 0.7)))
        for _, draw in sorted(parts, key=lambda x: -x[0]):    # far first
            draw()
        label = f"SIMULATED CAMERA {index} ({self.cameras[index][0][:24]})"
        cv2.putText(img, label, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
        return img
