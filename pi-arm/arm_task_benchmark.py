#!/usr/bin/env python3
"""Benchmark the repository's actual /arm-task subagent loop with Kimi as every model role.

The orchestration is deterministic Python around the prompts in .claude/agents and the rules in
.claude/skills/arm-task/SKILL.md. Subagents receive only explicitly read-only tools and independent
conversations. Only approved plan execution touches movement, in critic-selected chunks of <=6.

  ../xarm1s-agent/.venv/bin/python arm_task_benchmark.py --runs 1 --minutes 12

This is separate from kimi_benchmark.py, retained only as a single-agent baseline.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from kimi_benchmark import (provider_config, assistant_message, text_of, summarize_result,
                            mean_median_max, scripted_baseline)
from xarm_agent import kin

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
AGENTS = ROOT / ".claude" / "agents"
GOAL = ("Use the simulator only. Open the Nespresso Essenza Mini, take the pod from the bowl, seat it "
        "flat, close and lock the lid, brew, withdraw, and visually verify COMPLETE and 120 ml.")
CAMERAS_NOTE = "Configured simulated cameras: camera_index 0=corner, camera_index 1=top."
CONTEXT = f"""{GOAL}

Simulation is active; real hardware is not available or permitted. The machine is a dimension-informed
Nespresso Essenza Mini (33 x 8.4 x 20.4 cm nominal body), not manufacturer CAD. There is no calibrated
mapping from camera pixels to arm coordinates. Do not infer visual success from joint numbers.

{CAMERAS_NOTE}
The simulation kinematic model is exact in this benchmark (XARM_SIM_ERROR=0). Nominal joint waypoints
below are hypotheses to check, not safe trajectories to replay on the real arm.
Every candidate plan must support every geometric target with an explicit visual expectation.
Start conservative and preserve grip while transporting an object. Grasp only through grasp steps.
"""


def waypoint(name, f, s, h, grip):
    solution = kin.solve(f, s, h, grip, {i: (150, 850) for i in (3, 4, 5, 6)})
    return name, {"pose": [f, s, h], "gripper": grip, "joints": solution["joints"],
                  "pitch_deg": solution["pitch_deg"]}


WAYPOINTS = dict([
    waypoint("lid_handle_closed_open_hand", 18.5, 2.5, 20.4, 450),
    waypoint("lid_handle_open_held", 21.0, 2.5, 23.5, 610),
    waypoint("pod_in_bowl_open_hand", 14.0, -10.0, 2.5, 450),
    waypoint("pod_above_bowl_held", 14.0, -10.0, 5.0, 596),
    waypoint("pod_over_seat_held", 18.0, 2.5, 17.3, 596),
    waypoint("safe_above_seat_open_hand", 18.0, 2.5, 22.0, 450),
    waypoint("lid_open_open_hand", 21.0, 2.5, 23.5, 450),
    waypoint("lid_closed_held", 18.5, 2.5, 20.4, 610),
    waypoint("safe_above_closed_lid_open_hand", 18.5, 2.5, 23.5, 450),
    waypoint("button_closed_empty_hand", 11.5, 2.5, 20.6, 623),
    waypoint("button_retracted_empty_hand", 11.5, 2.5, 24.0, 623),
])
PLAN_CONTEXT = CONTEXT + "\nNominal waypoint candidates:\n" + json.dumps(WAYPOINTS, indent=2) + """
Gripper contact stops: near 610 for the lid handle, near 596 for the pod. Release by opening to 450.
Lift the pod vertically before moving sideways because it snags the bowl rim.
Put the pod into the chamber with the lid fully open; a crooked pod will prevent locking.
The brew wait needs a plan wait of 10000 ms with an expectation mentioning completed brewing and 120 ml.
Use the waypoint joints selectively: include approach/verification moves, releases, and safe retreats.
A correct plan normally needs 18-30 short steps, not random nudges around these known nominal points.
"""


def extract_json(text):
    """Extract the first complete JSON object, accepting the source prompts' fenced JSON format."""
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise ValueError(f"Response contained no complete JSON object: {text[-600:]}")


@dataclass
class Reply:
    text: str
    data: dict
    calls: int
    turns: int
    usage: dict


class Trial:
    def __init__(self, client, session, declarations, args, run):
        self.http = client
        self.session = session
        self.declarations = declarations
        self.args = args
        self.model = args.model
        self.thinking = args.thinking
        self.run = run
        self.started = time.perf_counter()
        self.log = (run / "agent_events.jsonl").open("w")
        self.calls = 0
        self.turns = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0}
        self.stages: dict[str, float] = {}

    def record(self, kind, data):
        self.log.write(json.dumps({"kind": kind, **data}, default=str) + "\n")
        self.log.flush()

    def budget(self):
        if time.perf_counter() - self.started >= self.args.minutes * 60:
            raise TimeoutError(f"Run exceeded {self.args.minutes} minutes")

    async def mcp(self, name, arguments=None):
        arguments = arguments or {}
        self.budget()
        self.calls += 1
        start = time.perf_counter()
        result = await self.session.call_tool(name, arguments)
        text, images = summarize_result(result)
        self.record("tool", {"name": name, "arguments": arguments, "text": text,
                            "elapsed_s": round(time.perf_counter() - start, 3)})
        if getattr(result, "isError", False):
            text = "ERROR: " + text
        return text, images

    async def role(self, name, prompt, images=None, max_turns=12):
        """Run one independent model conversation constrained by its source agent's tool list."""
        source = (AGENTS / f"{name}.md").read_text()
        declarations = self.declarations[name]
        messages = [{"role": "system", "content": source}, {"role": "user", "content": prompt}]
        final, turns, calls_before = "", 0, self.calls
        started = time.perf_counter()
        for turn in range(1, max_turns + 1):
            self.budget()
            payload = {
                "model": self.model, "messages": messages, "tools": declarations, "tool_choice": "auto",
                "max_tokens": 16384}
            if self.args.provider == "openrouter":
                payload["reasoning"] = {"effort": self.thinking}
            else:
                payload["reasoning_effort"] = self.thinking
            response = await self.http.post(self.args.url + "/chat/completions", json=payload,
                timeout=self.args.request_timeout)
            if response.status_code >= 400:
                raise RuntimeError(f"{name} model HTTP {response.status_code}: {response.text[:500]}")
            body = response.json()
            choice = body["choices"][0]
            message = choice["message"]
            self.usage["input_tokens"] += int((body.get("usage") or {}).get("prompt_tokens") or 0)
            self.usage["output_tokens"] += int((body.get("usage") or {}).get("completion_tokens") or 0)
            self.record("assistant", {"role": name, "turn": turn,
                                     "message": assistant_message(message), "usage": body.get("usage")})
            messages.append(assistant_message(message))
            final = text_of(message.get("content")) or final
            turns = turn
            if not message.get("tool_calls"):
                break
            for call in message["tool_calls"]:
                fn = call["function"]
                tool_name = fn["name"]
                if tool_name not in {d["function"]["name"] for d in declarations}:
                    raise PermissionError(f"{name} attempted unavailable tool {tool_name}")
                try:
                    arguments = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    text, tool_images = f"ERROR: invalid JSON arguments: {exc}", []
                else:
                    try:
                        text, tool_images = await self.call_tool(name, tool_name, arguments)
                    except PermissionError:
                        raise                      # capability violations must stop the trial
                    except Exception as exc:
                        text, tool_images = f"ERROR calling {tool_name}: {exc}", []
                self.record("subagent_tool", {"role": name, "name": tool_name, "arguments": arguments,
                                             "text": text, "image_count": len(tool_images)})
                messages.append({"role": "tool", "tool_call_id": call["id"], "name": tool_name,
                                 "content": text or "See returned image"})
                if tool_images:
                    self.attach_images(messages, tool_images, f"Image returned by {tool_name} for {name}")
        self.turns += turns
        self.stages[name] = self.stages.get(name, 0) + time.perf_counter() - started
        if not final:
            raise RuntimeError(f"{name} did not return a final response")
        return Reply(final, extract_json(final), self.calls - calls_before, turns, dict(self.usage))

    def attach_images(self, messages, images, note):
        content = [{"type": "text", "text": note}]
        for image in images:
            content.append({"type": "image_url", "image_url": {
                "url": f"data:{image['mimeType']};base64,{image['data']}"}})
        messages.append({"role": "user", "content": content})

    async def call_tool(self, role, name, args):
        if name == "Read":
            return await self.read_snapshot(args)
        allowed = TOOL_PERMISSIONS[role]
        if name not in allowed:
            raise PermissionError(f"{role} is read-only or movement-restricted and cannot call {name}")
        return await self.mcp(name, args)

    async def read_snapshot(self, args):
        path = Path(args["file_path"])
        if not path.is_absolute():
            path = self.run / path
        path = path.resolve()
        if not path.is_relative_to(self.run.resolve()) or not path.exists():
            # Models sometimes truncate long snapshot paths; resolve by unique basename inside
            # this run only. Still no access outside the run directory.
            matches = list(self.run.rglob(path.name))
            if len(matches) != 1:
                return (f"ERROR: no unique snapshot named {path.name} in this run "
                        f"({len(matches)} matches); use the exact path printed after 'saved:' by look", [])
            path = matches[0].resolve()
        if path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            raise PermissionError(f"Read is limited to this run's camera snapshots: {path}")
        data = path.read_bytes()
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        self.record("read_image", {"path": str(path)})
        return f"Image {path}", [{"data": base64.b64encode(data).decode(), "mimeType": mime}]

    async def direct(self, name, args=None):
        if name not in TOOL_PERMISSIONS["orchestrator"]:
            raise PermissionError(f"Orchestrator cannot call {name}")
        return await self.mcp(name, args)


# The same capabilities declared by .claude/agents, plus a restricted-image Read adapter.
TOOL_PERMISSIONS = {
    "scene-analyst": {"look", "arm_status", "recent_actions"},
    "arm-planner": {"arm_status", "list_poses", "recent_actions", "dry_run_plan"},
    "plan-critic": {"arm_status", "list_poses", "recent_actions", "dry_run_plan"},
    "step-verifier": {"look", "arm_status", "recent_actions"},
    "orchestrator": {"arm_status", "recent_actions", "run_plan", "hold_position", "look"},
}
# Explicitly fail closed if somebody gives a subagent a movement tool here or in the prompt files.
FORBIDDEN_SUBAGENT_TOOLS = {"move_servos", "move_servo", "nudge_servo", "move_tip", "run_plan",
                            "go_to_pose", "grasp", "measure_empty_grip", "hold_position", "save_pose"}
assert all(not FORBIDDEN_SUBAGENT_TOOLS.intersection(allowed)
           for role, allowed in TOOL_PERMISSIONS.items() if role != "orchestrator")


async def run_trial(http, args, index, runs_dir):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run = runs_dir / f"{stamp}-{index:02d}-arm-task"
    run.mkdir(parents=True)
    (run / "home").mkdir()
    env = dict(os.environ)
    env.update({"XARM_SIM_SCENE": "nespresso", "XARM_SIM_ERROR": "0", "XARM_SIM_POD": args.pod_offset,
                "XARM_SIM_CAMERAS": args.cameras, "XARM_SIM_LOG": str(run / "truth.json"),
                "XARM_AGENT_HOME": str(run / "home"), "XARM_MODE": "sim", "XARM_SIMULATE": "1"})
    params = StdioServerParameters(command=str(args.server), args=["serve", "--simulate"], env=env)
    started = time.perf_counter()
    trial = None
    outcome = {"run": str(run.relative_to(ROOT)), "success": False, "architecture": "repository /arm-task",
               "model": args.model, "subagent_model": args.model, "revisions": 0, "replans": 0}
    history = []
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                available = {tool.name: getattr(tool, "inputSchema", tool.input_schema)
                             for tool in (await session.list_tools()).tools}
                read_declaration = {"type": "function", "function": {
                    "name": "Read", "description": "Read one camera snapshot from this run.",
                    "parameters": {"type": "object", "properties": {"file_path": {"type": "string"}},
                                   "required": ["file_path"]}}}
                declarations = {}
                for role, allowed in TOOL_PERMISSIONS.items():
                    declarations[role] = [{"type": "function", "function": {
                        "name": name, "description": f"Repository-scoped {name} tool",
                        "parameters": available[name]}} for name in sorted(allowed)]
                    if role != "orchestrator":
                        declarations[role].append(read_declaration)
                trial = Trial(http, session, declarations, args, run)
                status_text, _ = await trial.direct("arm_status")
                status = json.loads(status_text)
                if not status.get("simulated") or (status.get("battery_volts") or 0) < 6.5:
                    raise RuntimeError(f"Unsafe or unexpected initial arm status: {status}")
                recent, _ = await trial.direct("recent_actions")
                joint_notes = ("Simulation uses exact nominal kinematics; no physical joint directions are assumed. "
                               "Use supplied nominal joint waypoints as candidates and visually verify them. "
                               "Initial recent_actions: " + recent)
                replans = 0
                final_verdict = None
                while replans <= 2:
                    trial.budget()
                    scene_reply = await trial.role(
                        "scene-analyst", f"{CONTEXT}\nJoint notes:\n{joint_notes}\nRecent verifier history:\n{json.dumps(history)}\n"
                        "Orchestrator clarification: 'problems' means PLANNING BLOCKERS only — a goal object "
                        "not visible in ANY camera, the arm not visible, or an unusable picture. Known limits "
                        "(no pixel-to-arm calibration, gripper open/closed state unknown, small HUD glyphs) "
                        "belong in grasp_notes or your plain notes, NOT in problems.")
                    scene = scene_reply.data
                    if scene.get("problems"):
                        # Orchestrator fixes the view before planning: ask the analyst to use the
                        # other camera too, and keep only problems that persist in every view.
                        outcome["scene_retries"] = outcome.get("scene_retries", 0) + 1
                        scene_reply = await trial.role(
                            "scene-analyst", f"{CONTEXT}\nJoint notes:\n{joint_notes}\n"
                            f"Your earlier report listed problems: {json.dumps(scene['problems'])}. "
                            "Re-examine BOTH cameras (camera_index 0 corner AND camera_index 1 top) with "
                            "grid=true and zoomed crops before concluding. An object visible in either "
                            "camera is visible; only list problems that persist in every camera. "
                            "The HUD text overlay is not the picture evidence; judge the drawn scene. "
                            "'problems' means PLANNING BLOCKERS only: a goal object invisible in every camera, "
                            "arm invisible, or unusable picture. Known limits (no pixel calibration, unknown "
                            "gripper state, unreadable HUD glyphs) go in notes, not problems.")
                        scene = scene_reply.data
                    if scene.get("problems"):
                        raise RuntimeError(f"Scene analyst could not establish the scene: {scene['problems']}")
                    common = (f"{PLAN_CONTEXT}\nScene report:\n{json.dumps(scene)}\n"
                              f"Joint notes:\n{joint_notes}\nPrior history:\n{json.dumps(history)}")
                    candidates = await asyncio.gather(*[
                        trial.role("arm-planner", common + f"\nYour assigned strategy: {strategy}.")
                        for strategy in ("safest", "observable")])
                    critic_prompt = (common + "\nCandidate plans:\n" +
                                     json.dumps([candidate.data for candidate in candidates]))
                    critic = await trial.role("plan-critic", critic_prompt)
                    if critic.data.get("verdict") == "REVISE":
                        if replans > 0:  # one revision round overall
                            raise RuntimeError(f"Plan needs more than the one permitted revision: {critic.data}")
                        critic = await trial.role(
                            "plan-critic", critic_prompt + "\nFirst critic request:\n" + json.dumps(critic.data) +
                            "\nApply the required_changes yourself now and return one final APPROVED checked plan. "
                            "Do not merely repeat REVISE.")
                        outcome["revisions"] += 1
                    if critic.data.get("verdict") != "APPROVE":
                        raise RuntimeError(f"Plan critic rejected task: {critic.text}")
                    steps = critic.data.get("steps") or []
                    check_text, _ = await trial.mcp("dry_run_plan", {"steps": steps})
                    if not json.loads(check_text).get("ok"):
                        raise RuntimeError(f"Approved plan fails independent deterministic check: {check_text}")
                    chunks = validate_chunks(critic.data.get("chunks"), len(steps))
                    failed = None
                    for start, end in chunks:
                        trial.budget()
                        result_text, _ = await trial.direct("run_plan", {
                            "steps": steps, "start_at": start, "max_steps": end - start, "snapshots": True})
                        result = json.loads(result_text)
                        expected = [{"id": steps[i].get("id"), "expect": steps[i].get("expect")}
                                    for i in range(start, end)]
                        verification = await trial.role(
                            "step-verifier", f"{GOAL}\nExpected:\n{json.dumps(expected)}\n"
                            f"Numeric result:\n{result_text}\nSnapshots before/after are included above.\n"
                            "Read both pictures before judging. For the final chunk also require a visible completed brew and cup at 120 ml.")
                        final_verdict = verification.data
                        trial.record("verification", {"chunk": [start, end], "data": final_verdict})
                        if verification.data.get("verdict") == "pass" and not result.get("stopped"):
                            continue
                        if verification.data.get("verdict") == "uncertain":
                            verification = await trial.role(
                                "step-verifier", uncertainty_prompt(expected, result_text, verification.text))
                            final_verdict = verification.data
                            if verification.data.get("verdict") == "pass" and not result.get("stopped"):
                                continue
                        failed = f"Chunk {start}:{end}: result={result}; verifier={verification.text}"
                        await trial.direct("hold_position")
                        break
                    if failed is None:
                        history.append({"final_verdict": final_verdict})
                        break
                    replans += 1
                    history.append({"failure": failed})
                    joint_notes += "\nPrevious failure and verifier evidence:\n" + failed
                    if replans > 2:
                        outcome["replan_limit_exhausted"] = True
                        break
        outcome["replans"] = min(replans, 2)
        outcome["history"] = history
    except TimeoutError as exc:
        outcome["timed_out"] = True
        outcome["error"] = str(exc)
    except Exception as exc:
        outcome["error"] = str(exc)
        outcome["traceback"] = traceback.format_exc()
    finally:
        outcome["wall_time_s"] = round(time.perf_counter() - started, 3)
        if trial:
            outcome["tool_calls"] = trial.calls
            outcome["turns"] = trial.turns
            outcome["usage"] = trial.usage
            outcome["stage_seconds"] = {name: round(sec, 3) for name, sec in trial.stages.items()}
            trial.record("outcome", outcome)
            trial.log.close()
    truth_file = run / "truth.json"
    if truth_file.exists():
        truth = json.loads(truth_file.read_text())
        outcome["success"] = bool(truth.get("complete") and truth.get("pod_seated")
                                  and truth.get("lid_locked") and truth.get("held") is None)
        outcome["truth"] = {key: truth.get(key) for key in
                            ("product_name", "pod_location", "pod_seated", "held", "lid_locked",
                             "brew_state", "cup_fill_ml", "events")}
    else:
        outcome["failure"] = "No executed arm movement produced simulator ground truth"
    (run / "result.json").write_text(json.dumps(outcome, indent=2) + "\n")
    return outcome


def uncertainty_prompt(expected, result, previous):
    return (f"Inspect the region more closely using look(crop=..., zoom=2-3, grid=true). "
            f"Do not move the arm. Resolve the previous uncertain verdict if possible.\n"
            f"Expected: {json.dumps(expected)}\nResult: {result}\nPrevious verdict: {previous}")


def validate_chunks(chunks, length):
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("Critic supplied no chunks")
    position = 0
    clean = []
    for chunk in chunks:
        if not isinstance(chunk, list) or len(chunk) != 2:
            raise ValueError(f"Invalid chunk {chunk}")
        start, end = chunk
        if start != position or not start < end <= length:
            raise ValueError(f"Chunk {chunk} is noncontiguous or out of range")
        # The skill caps chunks at 6; run_plan enforces it too. Split an oversized critic chunk
        # mechanically instead of discarding an otherwise approved plan.
        while end - start > 6:
            clean.append((start, start + 6))
            start += 6
        clean.append((start, end))
        position = end
    if position != length:
        raise ValueError(f"Chunks end at {position}, not final step {length}")
    return clean


async def main(args):
    args.url, key = provider_config(args.provider)
    args.server = ROOT / "xarm1s-agent" / ".venv" / "bin" / "xarm-agent"
    runs_dir = HERE / "runs" / (datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-arm-task-benchmark")
    runs_dir.mkdir(parents=True)
    results = []
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + key},
                                 timeout=httpx.Timeout(args.request_timeout, connect=20),
                                 limits=httpx.Limits(max_connections=6, max_keepalive_connections=3)) as client:
        for index in range(1, args.runs + 1):
            print(f"Starting repository /arm-task trial {index}/{args.runs}", flush=True)
            result = await run_trial(client, args, index, runs_dir)
            results.append(result)
            print(f"  success={result['success']} time={result['wall_time_s']:.1f}s "
                  f"calls={result.get('tool_calls', 0)} replans={result['replans']} run={result['run']}", flush=True)
    durations = [r["wall_time_s"] for r in results]
    summary = {
        "schema_version": 1,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "architecture": "Repository .claude/agents + /arm-task pipeline",
        "agent": {"provider": args.provider, "model": args.model, "thinking": args.thinking,
                  "all_roles_use_requested_model": True,
                  "transport": "OpenAI-compatible model API + official Python MCP client"},
        "controls": {"planners": ["safest", "observable"], "parallel_planners": True,
                     "read_only_subagents": True, "plan_critic": True, "dry_run_required": True,
                     "critic_chunk_cap": 6, "verify_each_chunk": True, "max_replans": 2,
                     "one_revision_round": True, "per_run_timeout_minutes": args.minutes},
        "results": results,
        "aggregate": {"successes": sum(r["success"] for r in results), "trials": len(results),
                      "success_rate": round(sum(r["success"] for r in results) / len(results), 4) if results else 0,
                      "wall_time_all_runs": mean_median_max(durations),
                      "wall_time_successful_runs": mean_median_max([r["wall_time_s"] for r in results if r["success"]])},
        "baseline_single_agent_report": "simulation-tasks/nespresso/kimi_benchmark.json",
        "scripted_baseline": scripted_baseline(),
        "limitations": ["Small model/sample evaluation, not hardware validation or a statistical reliability estimate",
                        "Initial nominal joint waypoints were given as simulation-only planning hypotheses",
                        "Source prompts' sonnet/inherit roles all use Kimi here to satisfy the requested model condition"],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"aggregate": summary["aggregate"], "output": str(args.output)}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--minutes", type=float, default=12)
    parser.add_argument("--request-timeout", type=float, default=180)
    parser.add_argument("--provider", default="privatemind")
    parser.add_argument("--model", default="kimi-k3-1-pro")
    parser.add_argument("--thinking", default="high")
    parser.add_argument("--cameras", default="corner,top")
    parser.add_argument("--pod-offset", default="0,0")
    parser.add_argument("--output", type=Path,
                        default=ROOT / "simulation-tasks" / "nespresso" / "arm_task_benchmark.json")
    parsed = parser.parse_args()
    if parsed.runs < 1 or parsed.minutes <= 0:
        parser.error("positive --runs and --minutes are required")
    asyncio.run(main(parsed))
