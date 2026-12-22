"""Dimension-informed Nespresso Essenza Mini pod-to-cup task.

The nominal 33 x 8.4 x 20.4 cm body proportions, top lever, capsule slot and controls target the
Nespresso Essenza Mini (OriginalLine). This is a stylised interaction model, not manufacturer CAD;
component locations are approximate and the real machine variant must be measured before use.

Enable with XARM_SIM_SCENE=nespresso and `xarm-agent serve --simulate`. This is a contact and
sequencing rehearsal, not a fluid, thermal, force, or real-machine model. Agent-facing task data
is available from task_bundle(); use sim_task.export_task_bundle to save it with a rehearsal.

Options (environment):
  XARM_SIM_POD="forward,side"  pod centre offset in cm, initially in the bowl
  XARM_SIM_CAMERAS=...         presets/custom cameras, as in sim_pen.py (default: corner)
  XARM_SIM_ERROR=0             make simulated arm geometry match kin.py exactly
  XARM_SIM_LOG=<file>          write task data and ground truth after each movement

World coordinates are (forward, height, side), in cm. Brewing advances with commanded move time
and plan waits, never wall-clock sleeps, so tests and traces are deterministic.
"""
from __future__ import annotations

import json
import math
import os
import struct

from . import kin, sim_pen
from .sim import SimController
from .sim_task import make_task_bundle, record_trace

START = {1: 454, 2: 525, 3: 740, 4: 200, 5: 302, 6: 493}
PRODUCT_NAME = "Nespresso Essenza Mini"
MACHINE_DEPTH, MACHINE_WIDTH, MACHINE_HEIGHT = 33.0, 8.4, 20.4
BOWL = (14.0, -10.0)                # forward, side; beside the machine's front half
BOWL_RADIUS, BOWL_RIM = 3.5, 2.2
POD_RADIUS, POD_HEIGHT = 1.45, 2.2
SEAT = (18.0, 17.0, 2.5)            # capsule centre below the opened top lever
BUTTON = (11.5, 20.6, 2.5)          # top brew control near the front of the machine
SPOUT = (8.0, 12.0, 2.5)
CUP = (7.0, 0.0, 2.5)
POD_HOLD_AT = 596
HANDLE_HOLD_AT = 610
RELEASE_AT = 500
CAMERAS = {
    "corner": ((58.0, 38.0, -48.0), (19.0, 10.0, 0.0), 58.0),
    "side": ((25.0, 28.0, -58.0), (21.0, 6.0, 1.0), 58.0),
    "top": ((22.0, 67.0, 0.0), (22.0, 0.0, 1.0), 62.0),
    "machine": ((45.0, 24.0, 28.0), (23.0, 7.0, 4.0), 55.0),
}


def _task():
    transfer = "Use observations and checked relative moves; never replay coordinates without calibration."
    steps = [
        ("open_lid", "Expose the pod chamber", ["Arm and machine are visibly clear of people and obstacles"],
         "Grasp the lid handle, follow its articulated arc, and release only when it stays open",
         ["Lid remains open and chamber is visible"], ["Handle missed", "Lid moves outside its expected arc"],
         "Release, withdraw, inspect, and approach the handle again", ["Arm is blocked", "Fingers collide with machine"]),
        ("pick_pod", "Lift one pod clear of the bowl", ["Lid opening is complete or no longer obstructs later motion"],
         "Open gripper, align across pod, descend gradually, grasp, then lift vertically before translating",
         ["Pod is visibly held", "Pod bottom is above bowl rim"], ["Pod stays in bowl", "Pod tips or bowl rim blocks lift"],
         "Raise if rim contact occurs, reopen, re-centre, and retry at most twice", ["Pod is crushed", "Movement remains blocked"]),
        ("seat_pod", "Seat the pod flat in the open chamber", ["Pod is held and clear of the bowl", "Lid is fully open"],
         "Translate above the chamber, align by camera, lower slowly, and release near the seat",
         ["Pod sits flat inside chamber", "Gripper opens empty"], ["Pod is tilted", "Pod is on machine or table"],
         "Withdraw and retrieve a dropped pod; do not force the lid onto a crooked pod", ["Pod location is unknown"]),
        ("close_lid", "Close and lock the lid", ["Pod is confirmed seated", "Fingers are clear of chamber"],
         "Withdraw, grasp the open handle, follow the closing arc, and release at the closed stop",
         ["Lid is closed and locked", "Fingers have withdrawn"], ["Lid springs back", "Lid will not lock"],
         "Reopen only after fingers are clear; inspect pod seating", ["Unexpected resistance", "Anything is inside the chamber"]),
        ("press_button", "Start brewing without another forceful motion", ["Pod is seated and lid is locked"],
         "Withdraw to a safe approach, close the empty gripper, touch the button, then retract",
         ["Brew indicator starts", "Coffee stream is visible"], ["No brew response", "Button is approached sideways"],
         "Retract and inspect lid and pod state; never keep increasing force", ["Machine moves", "Unexpected heat, liquid, or obstruction"]),
        ("verify_brew", "Confirm completion from camera evidence", ["Brewing has started"],
         "Keep the arm clear, wait through deterministic simulated brew time, and inspect the cup",
         ["Coffee is visibly in cup and brew state is complete"], ["Stream stops early", "Cup is displaced"],
         "Stop and report the observed state", ["Leak, spill, smoke, heat, or real-machine abnormality"]),
    ]
    step_dicts = [dict(zip(("id", "goal", "preconditions", "action_strategy", "success_evidence",
                            "failure_evidence", "recovery", "abort_if"), values)) | {"transfer_note": transfer}
                  for values in steps]
    recovery = [
        {"failure": "missed_pod", "evidence": ["Pod remains in bowl", "Gripper closes to empty stop"],
         "recovery": "Reopen, re-align by camera, descend gently; do not repeat an identical blocked move"},
        {"failure": "bowl_rim_collision", "evidence": ["Movement stops while pod edge is below rim"],
         "recovery": "Return toward bowl centre if clear, lift vertically above the rim, then translate"},
        {"failure": "pod_not_seated", "evidence": ["Pod is tilted, on the rim, or outside the chamber"],
         "recovery": "Keep lid open, withdraw fingers, retrieve and reseat; do not close over it"},
        {"failure": "lid_obstructed", "evidence": ["Lid angle stops changing", "Fingers remain near chamber"],
         "recovery": "Stop closing and withdraw; inspect the pod and chamber"},
        {"failure": "no_brew", "evidence": ["Button pressed but brew state remains idle"],
         "recovery": "Retract and inspect; do not press harder or bypass lid and pod checks"},
    ]
    geometry = {"units": "cm", "frame": "(forward, height, side), shoulder-frame table origin",
                "product_name": PRODUCT_NAME, "machine_type": "OriginalLine lever-lid capsule machine",
                "published_nominal_body_cm": {"depth": MACHINE_DEPTH, "width": MACHINE_WIDTH,
                                               "height": MACHINE_HEIGHT},
                "fidelity": "Dimension-informed stylised geometry, not manufacturer CAD; control locations are approximate",
                "bowl": {"centre_forward_side": BOWL, "radius": BOWL_RADIUS, "rim_height": BOWL_RIM},
                "pod": {"radius": POD_RADIUS, "height": POD_HEIGHT, "start_forward_side": list(BOWL)},
                "pod_seat_centre": list(SEAT), "button": list(BUTTON),
                "warning": "Nominal synthetic dimensions; conspicuously unsuitable for uncalibrated hardware replay"}
    return make_task_bundle(
        "nespresso", "Take a pod from a bowl, load the machine, close its lid, press brew, and verify coffee",
        step_dicts, recovery, geometry,
        completion_conditions=["pod_location == 'chamber'", "lid_locked", "brew_state == 'complete'",
                               "cup_fill_ml == 120"],
    )


TASK = _task()


def _add(a, b, k=1.0):
    return sim_pen._add(a, b, k)


def _dist(a, b):
    return math.dist(a, b)


class NespressoController(SimController):
    def __init__(self):
        super().__init__(positions=START, battery_mv=7850)
        self.geom = kin.DEFAULT if os.environ.get("XARM_SIM_ERROR") == "0" else sim_pen.WITH_ERROR
        dx, ds = (float(v) for v in (os.environ.get("XARM_SIM_POD") or "0,0").split(","))
        self.pod = {"centre": (BOWL[0] + dx, POD_HEIGHT / 2, BOWL[1] + ds), "yaw": 0.0,
                    "tilt": 0.0}
        self.cameras = sim_pen.parse_cameras(os.environ.get("XARM_SIM_CAMERAS") or "corner")
        self.lid_angle = 0.0
        self.held = None                 # pod, lid, or None
        self.pod_location = "bowl"      # bowl, held, chamber, table
        self.pod_seated = False
        self.lid_locked = False
        self.button_pressed = False
        self.brew_state = "idle"        # idle, brewing, complete
        self.brew_elapsed = 0.0
        self.cup_fill_ml = 0.0
        self.events: list[str] = []
        self.trace: list[dict] = []

    def pose(self, p):
        return kin.chain(p, self.geom)

    def lid_handle(self):
        # The Essenza-style top lever lifts and moves slightly toward the back of the machine.
        t = math.sin(math.radians(min(100.0, self.lid_angle) * 0.9))
        return (18.5 + 2.5 * t, MACHINE_HEIGHT + 3.1 * t, 2.5)

    def _event(self, text):
        if not self.events or self.events[-1] != text:
            self.events.append(text)

    def handle(self, packet: bytes) -> None:
        if packet[3] != 0x03:
            return super().handle(packet)
        before = dict(self.positions)
        super().handle(packet)
        duration_ms = struct.unpack_from("<H", packet, 5)[0]
        goal, self.positions = dict(self.positions), dict(before)
        steps = max(1, max(abs(goal[i] - before[i]) for i in goal) // 2)
        for n in range(1, steps + 1):
            trial = {i: round(before[i] + (goal[i] - before[i]) * n / steps) for i in goal}
            if not self._step(trial):
                break
        self.advance(duration_ms / 1000)
        record_trace(self, "move", {"targets": goal, "duration_ms": duration_ms})
        self._log()

    def _step(self, trial):
        old_grip = self.positions[1]
        if self.held:
            trial[1] = min(trial[1], POD_HOLD_AT if self.held == "pod" else HANDLE_HOLD_AT)
        old, new = self.pose(self.positions), self.pose(trial)
        if min(t[1] for t in new["tips"]) < -0.4 and min(t[1] for t in new["tips"]) < min(t[1] for t in old["tips"]):
            self._event("fingers hit the table")
            return False
        if self.held and trial[1] < RELEASE_AT:
            self._release(old)
        if self.held == "pod":
            ok = self._step_pod(old, new, trial)
        elif self.held == "lid":
            ok = self._step_lid(new, trial)
        else:
            self.positions = trial
            ok = True
        if ok:
            if trial[1] > old_grip and not self.held:
                self._try_grasp(new)
            self._check_button(new)
        return ok

    def _try_grasp(self, g):
        if self.positions[1] < 560:
            return
        pd = _dist(g["mid"], self.pod["centre"])
        if self.pod_location == "bowl" and self.held is None:
            high = g["mid"][1] > 3.4
            off = math.hypot(g["mid"][0] - self.pod["centre"][0], g["mid"][2] - self.pod["centre"][2])
            if off < 1.15 and g["mid"][1] >= -0.1 and g["pitch"] < -45 and not high:
                self.held, self.pod_location = "pod", "held"
                self.positions[1] = POD_HOLD_AT
                g = self.pose(self.positions)       # attachment is at the contact stop, not the requested closure
                self._pod_offset = _add(self.pod["centre"], g["mid"], -1)
                self._event("pod gripped; lift vertically to clear the bowl rim")
                self._place_pod(g)
                return
            if pd < 2.5:
                self._event("grasp failed: align above pod, point down, and reach its middle")
                return
        if _dist(g["mid"], self.lid_handle()) < 1.4:
            self.held = "lid"
            self.positions[1] = HANDLE_HOLD_AT
            self.lid_locked = False
            self._event("lid handle gripped; follow the lid arc")

    def _place_pod(self, g):
        # Preserve the pod's position within the jaws; fingertip length changes during closure.
        self.pod["centre"] = _add(g["mid"], getattr(self, "_pod_offset", (0.0, 0.0, 0.0)))
        self.pod["yaw"] = g["yaw"]

    def _step_pod(self, old, new, trial):
        before = dict(self.pod)
        self._place_pod(new)
        p = self.pod["centre"]
        bottom = p[1] - POD_HEIGHT / 2
        radial = math.hypot(p[0] - BOWL[0], p[2] - BOWL[1])
        if radial > BOWL_RADIUS - POD_RADIUS * .4 and bottom < BOWL_RIM and self.pod_location == "held":
            self.pod = before
            self._event("pod caught on bowl rim: lift vertically before moving sideways")
            return False
        if _dist(p, SEAT) < 4.0 and self.lid_angle < 85:
            self.pod = before
            self._event("pod insertion blocked: lid is not open")
            return False
        if bottom < -0.25:
            self.pod = before
            self._event("pod or fingers hit the table")
            return False
        self.positions = trial
        return True

    def _step_lid(self, new, trial):
        h = new["mid"][1]
        lateral = abs(new["mid"][2] - 2.5)
        # Closing the fingers lengthens their reach by about a centimetre; that alone must not
        # count as yanking the handle through its lower stop. Allow another centimetre on release.
        if lateral > 2.0 or h < 18.0 or h > 25.0:
            self._event("lid handle resisted: follow its vertical arc without pulling sideways")
            return False
        ratio = min(1.0, max(0.0, (h - MACHINE_HEIGHT) / 3.1))
        angle = min(100.0, ratio * 100.0)
        if angle < self.lid_angle - 5 and abs(new["mid"][0] - self.lid_handle()[0]) > 2.0:
            self._event("lid closing path is obstructed")
            return False
        if angle < 15 and _dist(new["mid"], self.pod["centre"]) < 1.8 and self.pod_location != "chamber":
            self._event("lid blocked by an unseated pod")
            return False
        if angle < 10 and self.pod_location == "chamber" and not self.pod_seated:
            self._event("lid will not lock: pod is crooked")
            return False
        self.lid_angle = angle
        self.lid_locked = angle < 8
        self.positions = trial
        return True

    def _release(self, g):
        what, self.held = self.held, None
        if what == "lid":
            if self.lid_angle < 8 and self.pod_location == "chamber" and self.pod_seated:
                self.lid_locked = True
                self._event("lid handle released at the closed, locked stop")
            elif self.lid_angle < 85:
                if self.pod_location == "chamber" and not self.pod_seated:
                    self.lid_angle = max(15.0, self.lid_angle)
                    self.lid_locked = False
                    self._event("lid remains blocked by a crooked pod")
                else:
                    self.lid_angle = 0.0
                    self.lid_locked = False
                    self._event("lid released before its open detent; it returned closed")
            else:
                self.lid_angle = 100.0
                self.lid_locked = False
                self._event("lid handle released")
            return
        if what != "pod":
            return
        p = self.pod["centre"]
        close = math.hypot(p[0] - SEAT[0], p[2] - SEAT[2]) < 0.85 and abs(p[1] - SEAT[1]) < 0.7
        if close and self.lid_angle >= 85:
            self.pod_location, self.pod_seated = "chamber", True
            self.pod["centre"] = SEAT
            self.pod["tilt"] = 0.0
            self._event("pod seated in chamber")
        elif self.lid_angle >= 85 and math.hypot(p[0] - SEAT[0], p[2] - SEAT[2]) < 2.0 and abs(p[1] - SEAT[1]) < 1.8:
            self.pod_location, self.pod_seated = "chamber", False
            self.pod["tilt"] = 35.0
            self._event("pod dropped crooked on chamber rim; do not force lid closed")
        else:
            self.pod_location, self.pod_seated = "table", False
            self.pod["centre"] = (p[0], POD_HEIGHT / 2, p[2])
            self._event("pod released onto table; retrieve it before closing the lid")

    def _check_button(self, g):
        distance = _dist(g["mid"], BUTTON)
        if distance > 2.0:
            self.button_pressed = False
        if self.positions[1] < 520 or distance > 0.9:
            return
        if self.button_pressed:
            return
        self.button_pressed = True
        if self.lid_locked and self.pod_location == "chamber" and self.pod_seated:
            self.brew_state, self.brew_elapsed = "brewing", 0.0
            self._event("brew started")
        else:
            self._event("button pressed but no brew: seat pod and lock lid first")

    def advance(self, seconds: float):
        """Advance logical time from simulated moves or plan waits; never use wall-clock timing."""
        if self.brew_state == "brewing":
            self.brew_elapsed = min(8.0, self.brew_elapsed + max(0.0, seconds))
            self.cup_fill_ml = round(120 * self.brew_elapsed / 8.0, 1)
            if self.brew_elapsed >= 8.0:
                self.brew_state = "complete"
                self.cup_fill_ml = 120.0
                self._event("brew complete: coffee is in the cup")
            self._log()

    def task_bundle(self):
        return TASK

    def truth(self):
        return {"schema_version": 1, "scene": "nespresso", "product_name": PRODUCT_NAME,
                "pod_location": self.pod_location,
                "pod_seated": self.pod_seated, "held": self.held, "lid_angle_deg": round(self.lid_angle, 1),
                "lid_locked": self.lid_locked, "button_pressed": self.button_pressed,
                "brew_state": self.brew_state, "brew_elapsed_s": self.brew_elapsed,
                "cup_fill_ml": self.cup_fill_ml, "pod": self.pod, "positions": self.positions,
                "events": self.events, "cameras": [name for name, _ in self.cameras],
                "complete": self.brew_state == "complete" and self.cup_fill_ml == 120.0,
                "task_bundle": self.task_bundle()}

    def _log(self):
        path = os.environ.get("XARM_SIM_LOG")
        if path:
            with open(path, "w") as fh:
                json.dump(self.truth(), fh)

    def frame(self, index: int = 0, size=(1280, 720)):
        import cv2
        import numpy as np
        if not 0 <= index < len(self.cameras):
            names = ", ".join(f"{i} = {n}" for i, (n, _) in enumerate(self.cameras))
            raise RuntimeError(f"Camera {index} is not connected. Simulated cameras: {names}.")
        cam = sim_pen.Camera(*self.cameras[index][1], size=size)
        img = np.full((size[1], size[0], 3), (150, 146, 142), np.uint8)

        def poly(pts, color):
            cs = cam.clip(pts)
            if len(cs) >= 3:
                cv2.fillPoly(img, [np.array([cam.px(c) for c in cs])], color, cv2.LINE_AA)

        def line(a, b, color, cm=0.4):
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

        poly([ground(-25, -40), ground(85, -40), ground(85, 65), ground(-25, 65)], (92, 128, 160))
        # Bowl: coloured floor, wall and rim; sufficient occlusion cues without a mesh engine.
        f, s = BOWL
        dot((f, 0.1, s), (190, 200, 215), BOWL_RADIUS)
        dot((f, BOWL_RIM * .45, s), (115, 135, 160), BOWL_RADIUS * .93)
        dot((f, BOWL_RIM * .5, s), (165, 185, 205), BOWL_RADIUS * .77)
        # Simple machine body and raised top.
        body = [(x, h, z) for x in (6.0, 39.0) for h in (0.0, MACHINE_HEIGHT)
                for z in (2.5 - MACHINE_WIDTH / 2, 2.5 + MACHINE_WIDTH / 2)]
        cs = [cam.cam(p) for p in body]
        hull = cv2.convexHull(np.array([cam.px(c) for c in cs]))
        cv2.fillConvexPoly(img, hull, (52, 52, 55), cv2.LINE_AA)
        poly([(7, MACHINE_HEIGHT, -1.5), (38, MACHINE_HEIGHT, -1.5),
              (38, MACHINE_HEIGHT, 6.5), (7, MACHINE_HEIGHT, 6.5)], (82, 82, 85))
        dot((SEAT[0], 5.05, SEAT[2]), (25, 25, 28), 2.15)
        dot((SEAT[0], 5.1, SEAT[2]), (12, 12, 15), 1.6)
        # Lid hinge, lid panel and handle show the actual articulated angle.
        hinge, handle = (26.0, MACHINE_HEIGHT - 1.0, 2.5), self.lid_handle()
        line(hinge, handle, (40, 40, 43), 2.0)
        line(_add(handle, (0.0, 0.0, -2.5)), _add(handle, (0.0, 0.0, 2.5)), (25, 25, 28), 0.75)
        dot(BUTTON, (65, 180, 70) if self.brew_state == "brewing" else (180, 180, 180), 0.7)
        # Cup and adding coffee level/stream.
        cup_x, _, cup_z = CUP
        dot((cup_x, 1.3, cup_z), (225, 225, 225), 2.1)
        dot((cup_x, 1.5, cup_z), (75, 75, 78), 1.65)
        if self.cup_fill_ml:
            dot((cup_x, 1.6, cup_z), (35, 65, 90), 1.5 * self.cup_fill_ml / 120.0)
        line(SPOUT, (SPOUT[0], SPOUT[1] - 0.7, SPOUT[2]), (30, 30, 32), 0.9)
        if self.brew_state == "brewing":
            line((SPOUT[0], SPOUT[1] - 0.7, SPOUT[2]), (cup_x, 1.6, cup_z), (35, 65, 90), 0.22)
        # Pod: a small metallic cylinder, with a coloured top and tilt warning.
        p = self.pod["centre"]
        if self.pod_location != "held" or self.held == "pod":
            line(_add(p, (0.0, 0.0, -POD_HEIGHT / 2)), _add(p, (0.0, 0.0, POD_HEIGHT / 2)),
                 (110, 110, 115), POD_RADIUS * 1.8)
            dot(p, (40, 70, 180) if not self.pod_seated or self.pod_location != "chamber" else (45, 130, 190), POD_RADIUS)
            if self.pod["tilt"]:
                line(p, _add(p, (2.0, 1.2, 0.0)), (45, 55, 210), 0.45)
        # Arm, shadows and fingertips reuse the fitted model.
        g = self.pose(self.positions)
        for t in g["tips"]:
            dot(ground(t[0], t[2]), (115, 120, 125), 0.45)
        poly([ground(-4.5, -4.5), ground(4.5, -4.5), ground(4.5, 4.5), ground(-4.5, 4.5)], (90, 80, 25))
        line((0, 0, 0), g["shoulder"], (120, 110, 30), 4.0)
        for a, b in (("shoulder", "elbow"), ("elbow", "wrist")):
            line(g[a], g[b], (190, 170, 30), 1.8)
        palm = _add(g["wrist"], g["axis"], 7.1)
        line(g["wrist"], palm, (190, 170, 30), 2.0)
        for t, sign in zip(g["tips"], (1, -1)):
            knuckle = _add(_add(palm, g["axis"], 2.6), g["jaw"], sign * (g["gap"] / 2 + 0.75))
            line(palm, knuckle, (45, 45, 45), 0.75)
            line(knuckle, t, (45, 45, 45), 0.75)
            dot(t, (15, 15, 15), 0.5)
        for j in ("shoulder", "elbow", "wrist"):
            dot(g[j], (230, 230, 230), 0.5)
        # Human-readable state is intentionally separate from agent ground truth.
        label = f"SIMULATED CAMERA {index} ({self.cameras[index][0]}) - NESPRESSO ESSENZA MINI"
        cv2.putText(img, label, (20, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
        status = f"POD {self.pod_location.upper()} | LID {self.lid_angle:.0f} deg" + (" LOCKED" if self.lid_locked else "")
        cv2.putText(img, status, (20, 73), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (245, 245, 245), 2, cv2.LINE_AA)
        brew = f"{self.brew_state.upper()} | CUP {self.cup_fill_ml:.0f} ml"
        cv2.putText(img, brew, (20, 106), cv2.FONT_HERSHEY_SIMPLEX, 0.65,
                    (80, 220, 100) if self.brew_state == "complete" else (245, 245, 245), 2, cv2.LINE_AA)
        return img
