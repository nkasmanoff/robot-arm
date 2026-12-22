"""Portable task knowledge shared by simulated scenes.

Every simulated task exposes ``task_bundle()`` with the same validated shape. The bundle is
agent-facing task knowledge, not permission to replay simulated servo positions on hardware.
``export_task_bundle`` writes it alongside a movement trace and frame paths when a rehearsal
exports its data. Add new scenes by implementing task_bundle and a truth() ground-truth view.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

SCHEMA_VERSION = 1
TRANSFER_LIMITATIONS = [
    "Simulator-only rehearsal: no claim of real-arm or real-machine safety.",
    "Servo and Cartesian coordinates are hypotheses requiring real-world calibration and dry-run checks.",
    "Synthetic camera pixels must not be used as real camera coordinates.",
    "Contact forces, friction, liquid, heat, and timing are approximate or not modelled.",
    "Verify every step with real camera evidence; stop before heating or dispensing until separately approved.",
]
STEP_KEYS = {"id", "goal", "preconditions", "action_strategy", "success_evidence",
             "failure_evidence", "recovery", "abort_if"}


def make_task_bundle(scene: str, goal: str, steps: list[dict], recovery: list[dict],
                     geometry: dict, **extra) -> dict:
    bundle = {
        "schema_version": SCHEMA_VERSION,
        "scene": scene,
        "goal": goal,
        "task_contract": {"steps": steps},
        "recovery_playbook": recovery,
        "geometry_estimate": geometry,
        "transfer_limitations": list(TRANSFER_LIMITATIONS),
        **extra,
    }
    validate_task_bundle(bundle)
    return bundle


def validate_task_bundle(bundle: dict) -> None:
    """Reject incomplete agent-facing task data at scene construction, not after a real run."""
    required = {"schema_version", "scene", "goal", "task_contract", "recovery_playbook",
                "geometry_estimate", "transfer_limitations"}
    if not required <= bundle.keys():
        raise ValueError(f"Task bundle is missing {sorted(required - bundle.keys())}")
    steps = bundle["task_contract"].get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("Every simulated task needs at least one task-contract step")
    identifiers = set()
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or not STEP_KEYS <= step.keys():
            missing = STEP_KEYS - set(step) if isinstance(step, dict) else STEP_KEYS
            raise ValueError(f"Task step {i} is missing {sorted(missing)}")
        if step["id"] in identifiers:
            raise ValueError(f"Duplicate task step id {step['id']!r}")
        identifiers.add(step["id"])
        for key in ("preconditions", "success_evidence", "failure_evidence", "abort_if"):
            if not isinstance(step[key], list) or not step[key]:
                raise ValueError(f"Task step {step['id']} needs non-empty {key}")
    for i, item in enumerate(bundle["recovery_playbook"]):
        if not isinstance(item, dict) or not {"failure", "evidence", "recovery"} <= item.keys():
            raise ValueError(f"Recovery item {i} needs failure, evidence, and recovery")


def record_trace(controller, action: str, arguments: dict) -> None:
    """Append a JSON-serialisable movement record in the standard rehearsal-trace format."""
    state = {k: v for k, v in controller.truth().items()
             if k not in ("task_bundle", "positions", "events", "ink", "pod")}
    events = getattr(controller, "events", [])
    previous_count = getattr(controller, "_trace_event_count", 0)
    new_events = events[previous_count:]
    controller._trace_event_count = len(events)
    controller.trace.append({"index": len(controller.trace), "action": action, "arguments": arguments,
                             "positions_after": dict(controller.positions), "state_after": state,
                             "new_events": new_events})


def export_task_bundle(controller, directory: str | Path, trace: list[dict] | None = None,
                       frames: dict[str, str] | None = None,
                       validation: dict | None = None) -> dict[str, str]:
    """Export the standard bundle; reused by every scene's successful or failed rehearsal."""
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    bundle = copy.deepcopy(controller.task_bundle())
    validate_task_bundle(bundle)
    if frames:
        bundle["reference_frames"] = dict(frames)
    path = out / "task_bundle.json"
    path.write_text(json.dumps(bundle, indent=2) + "\n")
    written = {"task_bundle": str(path)}
    if trace is not None:
        path = out / "successful_trace.jsonl"
        path.write_text("".join(json.dumps(item) + "\n" for item in trace))
        written["trace"] = str(path)
    if validation is not None:
        path = out / "validation_report.json"
        path.write_text(json.dumps(validation, indent=2) + "\n")
        written["validation"] = str(path)
    return written
