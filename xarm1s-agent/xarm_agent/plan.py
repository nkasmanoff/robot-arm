"""Plans: a list of steps that planner agents write, a checker that predicts what each step
would do WITHOUT moving the arm, and a runner that executes a few steps at a time.

Step format (JSON objects):

    {"action": "move",  "targets": {"6": 520, "5": 400}, "duration_ms": 1500}
    {"action": "nudge", "servo_id": 4, "delta": -40, "duration_ms": 800}
    {"action": "pose",  "name": "home", "duration_ms": 2000}
    {"action": "grasp", "close_to": 620}
    {"action": "wait",  "ms": 500}

Any step may also carry "id" (a label), "expect" (what should be true afterwards, in plain
words, for the verifier) and "note". Unknown keys are kept and ignored.
"""
from __future__ import annotations

import threading

from . import config
from .arm import POS_MAX, POS_MIN, SERVO_IDS, ArmError, ArmIOError, plan_move, to_range

ACTIONS = ("move", "nudge", "pose", "grasp", "wait")
HARD_CHUNK_CAP = 12      # run_plan never runs more steps than this in one call
LONG_PLAN = 30
MAX_WAIT_MS = 10_000

# Set by hold_position so a running chunk stops after the current step.
abort = threading.Event()


def _int(value, what: str) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what} {value!r} is not a number") from None
    if number != number or abs(number) > 1e6:
        raise ValueError(f"{what} {value!r} is not a usable number")
    return int(round(number))


def normalize_step(raw, poses: dict) -> dict:
    """Return a cleaned copy of one step, or raise ValueError saying what is wrong."""
    if not isinstance(raw, dict):
        raise ValueError("a step must be an object like {\"action\": \"move\", ...}")
    action = raw.get("action")
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}, got {action!r}")
    step = dict(raw)
    if action == "move":
        targets = raw.get("targets")
        if not isinstance(targets, dict) or not targets:
            raise ValueError("move needs targets, e.g. {\"6\": 520}")
        step["targets"] = {}
        for key, value in targets.items():
            sid = _int(key, "servo id")
            if sid not in SERVO_IDS:
                raise ValueError(f"servo id {sid} is not 1-6")
            step["targets"][sid] = _int(value, f"servo {sid} position")
    elif action == "nudge":
        sid = _int(raw.get("servo_id"), "servo_id")
        if sid not in SERVO_IDS:
            raise ValueError(f"servo id {sid} is not 1-6")
        step["servo_id"] = sid
        step["delta"] = _int(raw.get("delta"), "delta")
    elif action == "pose":
        name = str(raw.get("name", "")).strip().lower()
        if name not in poses:
            raise ValueError(f"no pose called {name!r}; saved poses: {sorted(poses) or 'none'}")
        step["name"] = name
    elif action == "grasp":
        step["close_to"] = _int(raw.get("close_to"), "close_to")
        step["servo_id"] = _int(raw.get("servo_id", 1), "servo_id")
        if step["servo_id"] not in SERVO_IDS:
            raise ValueError(f"servo id {step['servo_id']} is not 1-6")
    elif action == "wait":
        step["ms"] = _int(raw.get("ms"), "ms")
        if not 0 <= step["ms"] <= MAX_WAIT_MS:
            raise ValueError(f"wait ms must be 0-{MAX_WAIT_MS}")
    if action in ("move", "nudge", "pose"):
        step["duration_ms"] = _int(raw.get("duration_ms", 1000), "duration_ms")
    return step


def _targets_of(step: dict, pos: dict[int, int], poses: dict) -> dict[int, int]:
    if step["action"] == "move":
        return dict(step["targets"])
    if step["action"] == "nudge":
        sid = step["servo_id"]
        return {sid: to_range(pos[sid] + step["delta"])}
    if step["action"] == "pose":
        return {int(k): int(v) for k, v in poses[step["name"]].items()}
    return {step["servo_id"]: step["close_to"]}          # grasp


def check(steps, start: dict[int, int], cfg: dict) -> dict:
    """Predict what each step would do from `start`, without touching the arm.

    Applies the same limit clamping and speed guard as real moves. Errors mean the plan cannot
    run as written; warnings mean it will run but not quite as asked."""
    errors: list[str] = []
    warnings: list[str] = []
    out_steps: list[dict] = []
    poses = cfg["poses"]
    if not isinstance(steps, list) or not steps:
        return {"ok": False, "errors": ["steps must be a non-empty list"], "warnings": [],
                "steps": [], "end_positions": dict(start), "total_seconds": 0}
    if len(steps) > LONG_PLAN:
        warnings.append(f"plan has {len(steps)} steps; plans over {LONG_PLAN} are hard to verify. Split it.")
    if not cfg.get("calibrated"):
        warnings.append("joint limits are uncalibrated defaults (run `xarm-agent calibrate`); "
                        "predicted clamping may differ from the arm's real range")
    big = int(cfg["big_jump_units"])
    pos = dict(start)
    total_ms = 0
    no_expect = 0
    for i, raw in enumerate(steps):
        label = f"step {i}" + (f" ({raw['id']})" if isinstance(raw, dict) and raw.get("id") else "")
        try:
            step = normalize_step(raw, poses)
        except ValueError as exc:
            errors.append(f"{label}: {exc}")
            out_steps.append({"index": i, "error": str(exc)})
            continue
        info: dict = {"index": i, "id": step.get("id"), "action": step["action"]}
        if step["action"] == "wait":
            info["duration_ms"] = step["ms"]
            total_ms += step["ms"]
        else:
            try:
                clean, duration, notes = plan_move(_targets_of(step, pos, poses), pos, cfg,
                                                   step.get("duration_ms", 600))
            except ArmError as exc:
                errors.append(f"{label}: {exc}")
                out_steps.append({**info, "error": str(exc)})
                continue
            travel = {s: abs(clean[s] - pos[s]) for s in clean}
            for sid, dist in travel.items():
                if dist > big:
                    warnings.append(f"{label}: servo {sid} travels {dist} units in one step; consider splitting it")
            for note in notes:
                if "clamped" in note:
                    warnings.append(f"{label}: {note}")
            info.update({"targets": clean, "travel": travel, "duration_ms": duration, "notes": notes})
            total_ms += duration
            pos.update(clean)
        if not step.get("expect"):
            no_expect += 1
        out_steps.append(info)
    if no_expect:
        warnings.append(f"{no_expect} step(s) have no 'expect' text, so a verifier has nothing to judge them against")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "steps": out_steps,
            "end_positions": pos, "total_seconds": round(total_ms / 1000, 1)}


def _run_step(arm, step: dict) -> dict:
    action = step["action"]
    if action == "wait":
        seconds = step["ms"] / 1000
        scene = getattr(arm, "sim_controller", None)
        if scene is not None and hasattr(scene, "advance"):
            from .sim_task import record_trace
            scene.advance(seconds)
            record_trace(scene, "wait", {"ms": step["ms"]})
        arm._sleep(seconds)
        return {"waited_ms": step["ms"]}
    if action == "nudge":
        return arm.nudge(step["servo_id"], step["delta"], step["duration_ms"])
    if action == "grasp":
        return arm.grasp(step["close_to"], servo_id=step["servo_id"])
    targets = step["targets"] if action == "move" else {
        int(k): int(v) for k, v in arm.cfg["poses"][step["name"]].items()}
    return arm.move(targets, step["duration_ms"])


def run(arm, steps, start_at: int = 0, max_steps: int | None = None) -> dict:
    """Run up to max_steps steps beginning at start_at, stopping early on an error, an arm that
    ends further than `plan_tolerance` from a commanded target, or hold_position."""
    cfg = arm.cfg
    report = check(steps, arm.positions(), cfg)
    if not report["ok"]:
        raise ArmError("Plan not run, it has errors: " + "; ".join(report["errors"]))
    if not isinstance(start_at, int) or not 0 <= start_at < len(steps):
        raise ArmError(f"start_at must be 0-{len(steps) - 1}")
    cap = min(int(cfg["max_plan_chunk"]), HARD_CHUNK_CAP)
    count = cap if max_steps is None else max(1, min(int(max_steps), cap))
    tolerance = int(cfg["plan_tolerance"])
    abort.clear()
    results: list[dict] = []
    stopped = None
    index = start_at
    for index in range(start_at, min(start_at + count, len(steps))):
        step = normalize_step(steps[index], cfg["poses"])
        label = step.get("id") or f"step {index}"
        try:
            res = _run_step(arm, step)
        except ArmIOError as exc:
            done = ", ".join(str(r["index"]) for r in results) or "none"
            raise ArmIOError(f"{exc} (plan stopped at {label}; steps completed in this call: {done})") from exc
        except ArmError as exc:
            stopped = f"{label} failed: {exc}"
            break
        entry = {"index": index, "id": step.get("id"), "action": step["action"], "expect": step.get("expect"), **res}
        results.append(entry)
        after, commanded = res.get("positions_after"), res.get("commanded")
        if after and commanded and step["action"] != "grasp":
            worst = max(abs(after[s] - commanded[s]) for s in commanded)
            entry["worst_error"] = worst
            if worst > tolerance:
                stopped = (f"{label} ended {worst} units from its target (tolerance {tolerance}); "
                           "something may be blocking a joint")
                break
        if abort.is_set():
            stopped = "stopped by hold_position"
            break
    ran_to = results[-1]["index"] if results else start_at - 1
    next_index = ran_to + 1
    return {"ran": [r["index"] for r in results], "next_index": next_index,
            "done": stopped is None and next_index >= len(steps), "stopped": stopped,
            "warnings": report["warnings"], "results": results}
