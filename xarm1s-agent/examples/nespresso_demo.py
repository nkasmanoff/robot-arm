#!/usr/bin/env python3
"""Run and export the deterministic Nespresso rehearsal entirely against simulated hardware.

From xarm1s-agent:
  .venv/bin/python examples/nespresso_demo.py
  .venv/bin/python examples/nespresso_demo.py --output /tmp/nespresso-rehearsal

This driver rehearses the scene; it is not an agent policy and cannot be replayed on real hardware.
The reusable output conventions are in sim_task.py and simulation-tasks/README.md.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from xarm_agent import config, kin, plan, sim
from xarm_agent.sim_nespresso import BOWL, BUTTON, SEAT
from xarm_agent.sim_task import export_task_bundle

ROOT = Path(__file__).resolve().parents[2]
LIMITS = {i: (150, 850) for i in (3, 4, 5, 6)}


class Rehearsal:
    """Small checked driver for the happy path; failure cases live in tests/test_sim_nespresso.py."""

    def __init__(self):
        self.arm = sim.make_arm(dict(config.DEFAULTS))
        self.c = self.arm.sim_controller
        self.checkpoints: dict[str, dict] = {}
        self.images: dict[str, object] = {}

    def tip(self, forward, side, height, gripper=None):
        actual_grip = self.c.positions[1] if gripper is None else gripper
        solution = kin.solve(forward, side, height, actual_grip, LIMITS)
        targets = dict(solution["joints"])
        if gripper is not None:
            targets[1] = gripper
        result = self.arm.move(targets, 1500)
        arrived = all(result["positions_after"][sid] == pos for sid, pos in targets.items())
        if not arrived:
            raise RuntimeError(f"Move to {(forward, side, height)} was blocked: {self.c.events[-1:]}")
        return result

    def release(self):
        self.arm.move({1: 450}, 500)

    def checkpoint(self, name):
        self.checkpoints[name] = {k: v for k, v in self.c.truth().items()
                                  if k not in ("task_bundle", "pod", "positions", "events")}
        self.images[name] = self.c.frame(0)

    def open_lid(self):
        self.tip(18.5, 2.5, 20.4, gripper=450)
        self.arm.grasp(650)
        assert self.c.held == "lid", self.c.events
        self.tip(21.0, 2.5, 23.6)
        self.release()
        assert self.c.lid_angle >= 85 and self.c.held is None, self.c.events
        self.checkpoint("lid_open")

    def pick_pod(self):
        self.tip(BOWL[0], BOWL[1], 2.5, gripper=450)
        self.arm.grasp(650)
        assert self.c.held == "pod", self.c.events
        self.tip(BOWL[0], BOWL[1], 5.0)
        assert self.c.pod_location == "held", self.c.events
        self.checkpoint("pod_held")

    def insert_pod(self):
        offset = self.c._pod_offset
        self.tip(SEAT[0] - offset[0], SEAT[2] - offset[2], SEAT[1] - offset[1])
        self.release()
        assert self.c.pod_location == "chamber" and self.c.pod_seated, self.c.events
        self.tip(18.0, 2.5, 22.0, gripper=450)
        self.checkpoint("pod_seated")

    def close_lid(self):
        self.tip(21.0, 2.5, 23.5, gripper=450)
        self.arm.grasp(650)
        assert self.c.held == "lid", self.c.events
        self.tip(18.5, 2.5, 20.4)
        self.release()
        assert self.c.lid_locked and self.c.held is None, self.c.events
        self.tip(18.5, 2.5, 23.5, gripper=450)
        self.checkpoint("lid_locked")

    def press_button(self):
        self.tip(BUTTON[0], BUTTON[2], BUTTON[1], gripper=450)
        self.arm.move({1: 623}, 800)
        assert self.c.brew_state == "brewing", self.c.events
        self.tip(BUTTON[0], BUTTON[2], 24.0)
        self.checkpoint("brew_started")

    def finish(self):
        result = plan.run(self.arm, [{"action": "wait", "ms": 10000,
                                      "expect": "Brew completes with 120 ml in the cup"}], 0)
        assert result["done"], result
        assert self.c.truth()["complete"], self.c.events
        self.checkpoint("brew_complete")
        return self


def execute_rehearsal():
    """Run all checked stages, shared by CLI and regression tests."""
    rehearsal = Rehearsal()
    rehearsal.open_lid()
    rehearsal.pick_pod()
    rehearsal.insert_pod()
    rehearsal.close_lid()
    rehearsal.press_button()
    return rehearsal.finish()


def export_rehearsal(rehearsal, output: Path):
    import cv2

    output.mkdir(parents=True, exist_ok=True)
    frames_dir = output / "reference_frames"
    frames_dir.mkdir(exist_ok=True)
    frames = {}
    final = rehearsal.c.truth()
    for name, image in rehearsal.images.items():
        relative = f"reference_frames/{name}.jpg"
        ok, encoded = cv2.imencode(".jpg", image)
        if not ok:
            raise RuntimeError(f"Could not encode {name}")
        (output / relative).write_bytes(encoded.tobytes())
        frames[name] = relative
    validation = {
        "scene": "nespresso",
        "simulation_complete": final["complete"],
        "hardware_tested": False,
        "real_world_approved": False,
        "ground_truth": {k: v for k, v in final.items() if k != "task_bundle"},
        "checkpoints": rehearsal.checkpoints,
        "movement_count": len(rehearsal.c.trace),
        "verification_note": "Checks simulator state only; synthetic images and coordinates are not real-world validation.",
    }
    return export_task_bundle(rehearsal.c, output, rehearsal.c.trace, frames, validation)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "simulation-tasks" / "nespresso")
    args = parser.parse_args()
    # A CLI call always creates its own simulator, never a hardware connection.
    os.environ["XARM_SIM_SCENE"] = "nespresso"
    os.environ["XARM_SIM_ERROR"] = "0"
    os.environ["XARM_SIM_CAMERAS"] = "corner,top"
    rehearsal = Rehearsal()
    for stage in (rehearsal.open_lid, rehearsal.pick_pod, rehearsal.insert_pod,
                  rehearsal.close_lid, rehearsal.press_button, rehearsal.finish):
        stage()
    written = export_rehearsal(rehearsal, args.output)
    print(json.dumps({"complete": rehearsal.c.truth()["complete"], "events": rehearsal.c.events,
                      "movements_and_waits": len(rehearsal.c.trace), "artifacts": written}, indent=2))


if __name__ == "__main__":
    main()
