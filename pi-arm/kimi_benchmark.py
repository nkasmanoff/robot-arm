#!/usr/bin/env python3
"""Independent, genuinely model-driven Nespresso simulation trials.

Kimi selects and calls every action through the official Python MCP client. This intentionally does
not use examples/nespresso_demo.py or its successful trajectory. Runs create fresh simulators and
separate configuration folders; no real-arm connection is possible.

  ../xarm1s-agent/.venv/bin/python kimi_benchmark.py --runs 3 --minutes 8

The summary separates wall-clock agent time from scripted replay time. Costs often report zero for
private/custom endpoints; use the recorded token usage instead of assuming they are free.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import os
import statistics
import subprocess
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PYTHON = ROOT / "xarm1s-agent" / ".venv" / "bin" / "python"
SERVER = ROOT / "xarm1s-agent" / ".venv" / "bin" / "xarm-agent"
PROMPT = HERE / "AGENT_NESPRESSO.md"
DEFAULT_OUTPUT = ROOT / "simulation-tasks" / "nespresso" / "kimi_benchmark.json"
MAX_TOOL_CALLS = 60


def provider_config(name="privatemind"):
    # Built-in providers (e.g. openrouter) are not in models.json; use their standard endpoint
    # and the provider environment key, mirroring Pi's credential resolution.
    builtin = {
        "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
        "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    }
    if name in builtin:
        url, env_name = builtin[name]
        key = os.environ.get(env_name, "")
        if not key:
            auth_path = Path.home() / ".pi" / "agent" / "auth.json"
            if auth_path.exists():
                key = (json.loads(auth_path.read_text()).get(name) or {}).get("key", "")
        if not key:
            raise RuntimeError(f"No {env_name} or stored credential for {name}")
        return url, key
    config_path = Path.home() / ".pi" / "agent" / "models.json"
    config = json.loads(config_path.read_text())
    provider = config["providers"][name]
    key = provider.get("apiKey", "")
    if key.startswith("${") and key.endswith("}"):
        key = os.environ.get(key[2:-1], "")
    elif key.startswith("$"):
        key = os.environ.get(key[1:], "")
    if key.startswith("!"):
        # Mirror the credential mechanism in the user's own trusted Pi model configuration.
        resolved = subprocess.run(key[1:], shell=True, capture_output=True, text=True, timeout=15)
        if resolved.returncode:
            raise RuntimeError(f"Credential resolver for {name} exited {resolved.returncode}: {resolved.stderr[:200]}")
        key = resolved.stdout.strip()
    if not key:
        # Same fallback order as Pi: stored provider authentication after model config/environment.
        auth_path = Path.home() / ".pi" / "agent" / "auth.json"
        if auth_path.exists():
            key = (json.loads(auth_path.read_text()).get(name) or {}).get("key", "")
    if not key:
        raise RuntimeError(f"No usable API key resolved for {name}")
    return provider["baseUrl"].rstrip("/"), key


def camera_note(cameras):
    return "Cameras: " + "; ".join(f"camera_index {i} is the {name} camera"
                                  for i, name in enumerate(cameras.split(","))) + "."


def assistant_message(message):
    """Retain only fields safe/valid to replay to an OpenAI-compatible chat-completions endpoint."""
    out = {key: message[key] for key in ("role", "content", "tool_calls") if key in message}
    if "reasoning_content" in message:
        out["reasoning_content"] = message["reasoning_content"]
    return out


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def summarize_result(result):
    texts, images = [], []
    for block in result.content:
        if getattr(block, "type", None) == "text":
            texts.append(block.text)
        elif getattr(block, "type", None) == "image":
            images.append({"data": block.data, "mimeType": getattr(block, "mimeType", block.mime_type)})
    return "\n".join(texts), images


def mean_median_max(items):
    return {"mean_s": round(statistics.mean(items), 3) if items else None,
            "median_s": round(statistics.median(items), 3) if items else None,
            "max_s": round(max(items), 3) if items else None}


async def run_trial(client, url, model, thinking, args, index, runs_dir):
    started = time.perf_counter()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run = runs_dir / f"{stamp}-{index:02d}-kimi-essenza"
    run.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ)
    env.update({"XARM_SIM_SCENE": "nespresso", "XARM_SIM_ERROR": "0",
                "XARM_SIM_POD": args.pod_offset, "XARM_SIM_CAMERAS": args.cameras,
                "XARM_SIM_LOG": str(run / "truth.json"), "XARM_AGENT_HOME": str(run / "home"),
                "XARM_MODE": "sim", "XARM_SIMULATE": "1"})
    (run / "home").mkdir()
    parameters = StdioServerParameters(command=str(SERVER), args=["serve", "--simulate"], env=env)
    prompt = PROMPT.read_text() + "\n\n" + camera_note(args.cameras)
    messages = [{"role": "system", "content": prompt},
                {"role": "user", "content": "Load the visible pod into the Nespresso Essenza Mini, "
                 "lock its lid, brew coffee, and visually verify that the cup reaches 120 ml. Then stop."}]
    events, calls, usage, final_text = [], [], {"input_tokens": 0, "output_tokens": 0}, ""
    outcome = {"run": str(run.relative_to(ROOT)), "success": False, "timed_out": False,
               "tool_calls": 0, "turns": 0, "model": model, "thinking": thinking}
    log = (run / "agent_events.jsonl").open("w")

    def record(kind, data):
        log.write(json.dumps({"kind": kind, **data}, default=str) + "\n")
        log.flush()

    try:
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                declarations = [{"type": "function", "function": {
                    "name": tool.name, "description": tool.description,
                    "parameters": getattr(tool, "inputSchema", tool.input_schema)}}
                    for tool in tools if tool.name != "measure_empty_grip"]
                record("tools", {"names": [tool.name for tool in tools]})
                for turn in range(1, MAX_TOOL_CALLS + 1):
                    if time.perf_counter() - started >= args.minutes * 60:
                        outcome["timed_out"] = True
                        break
                    response = await client.post(url + "/chat/completions", json={
                        "model": model, "messages": messages, "tools": declarations, "tool_choice": "auto",
                        "reasoning_effort": thinking, "max_tokens": 8192,
                    }, timeout=args.request_timeout)
                    record("model_http", {"status": response.status_code, "turn": turn})
                    if response.status_code >= 400:
                        raise RuntimeError(f"Model API HTTP {response.status_code}: {response.text[:800]}")
                    body = response.json()
                    choice = body["choices"][0]
                    message = choice["message"]
                    for key in ("prompt_tokens", "completion_tokens"):
                        out_key = "input_tokens" if key == "prompt_tokens" else "output_tokens"
                        usage[out_key] += int((body.get("usage") or {}).get(key) or 0)
                    record("assistant", {"turn": turn, "message": assistant_message(message),
                                        "finish_reason": choice.get("finish_reason"), "usage": body.get("usage")})
                    messages.append(assistant_message(message))
                    outcome["turns"] = turn
                    tool_calls = message.get("tool_calls") or []
                    if not tool_calls:
                        final_text = text_of(message.get("content"))
                        break
                    for call in tool_calls:
                        fn = call["function"]
                        name = fn["name"]
                        try:
                            arguments = json.loads(fn.get("arguments") or "{}")
                        except json.JSONDecodeError as exc:
                            arguments = {}
                            error = f"Invalid tool arguments: {exc}"
                        else:
                            error = None
                        calls.append(name)
                        outcome["tool_calls"] += 1
                        tool_started = time.perf_counter()
                        try:
                            if error:
                                raise ValueError(error)
                            result = await session.call_tool(name, arguments)
                            text, images = summarize_result(result)
                            if getattr(result, "isError", False):
                                text = "ERROR: " + text
                        except Exception as exc:
                            text, images = f"ERROR calling {name}: {exc}", []
                        elapsed = time.perf_counter() - tool_started
                        saved_images = []
                        for image_number, image in enumerate(images):
                            suffix = ".jpg" if "jpeg" in image["mimeType"] else ".png"
                            path = run / f"call-{len(calls):03d}-{name}-{image_number}{suffix}"
                            path.write_bytes(base64.b64decode(image["data"]))
                            saved_images.append(path.name)
                        record("tool", {"turn": turn, "name": name, "arguments": arguments,
                                        "elapsed_s": round(elapsed, 3), "text": text,
                                        "images": saved_images})
                        messages.append({"role": "tool", "tool_call_id": call["id"], "name": name,
                                         "content": text or ("Image saved: " + ", ".join(saved_images))})
                        if images:
                            content = [{"type": "text", "text": f"Camera image returned by {name}; inspect it before deciding the next action."}]
                            for image in images:
                                content.append({"type": "image_url", "image_url": {
                                    "url": f"data:{image['mimeType']};base64,{image['data']}"}})
                            messages.append({"role": "user", "content": content})
                        if time.perf_counter() - started >= args.minutes * 60:
                            outcome["timed_out"] = True
                            break
                        if outcome["tool_calls"] >= MAX_TOOL_CALLS:
                            break
                    if outcome["timed_out"] or outcome["tool_calls"] >= MAX_TOOL_CALLS:
                        break
    except Exception as exc:
        details = traceback.format_exc()
        outcome["error"] = str(exc)
        outcome["traceback"] = details
        record("error", {"error": str(exc), "traceback": details})
    finally:
        outcome["wall_time_s"] = round(time.perf_counter() - started, 3)
        log.close()
    truth_file = run / "truth.json"
    if truth_file.exists():
        truth = json.loads(truth_file.read_text())
        outcome["success"] = bool(truth.get("complete") and truth.get("lid_locked")
                                  and truth.get("pod_location") == "chamber" and truth.get("held") is None)
        outcome["truth"] = {key: truth.get(key) for key in
                            ("product_name", "pod_location", "pod_seated", "held", "lid_locked",
                             "brew_state", "cup_fill_ml", "events")}
    else:
        outcome["failure"] = "Simulator was never moved by the agent"
    outcome["usage"] = usage
    outcome["tool_names"] = {name: calls.count(name) for name in sorted(set(calls))}
    outcome["final_text"] = final_text
    (run / "result.json").write_text(json.dumps(outcome, indent=2) + "\n")
    return outcome


def scripted_baseline():
    start = time.perf_counter()
    output = Path("/tmp/nespresso-scripted-timing")
    result = subprocess.run([str(PYTHON), str(ROOT / "xarm1s-agent" / "examples" / "nespresso_demo.py"),
                             "--output", str(output)], capture_output=True, text=True, timeout=60)
    data = json.loads(result.stdout)
    return {"wall_time_s": round(time.perf_counter() - start, 3), "success": bool(data["complete"]),
            "note": "Deterministic controller replay, separate from model trials"}


async def main(args):
    url, key = provider_config(args.provider)
    timeout = httpx.Timeout(args.request_timeout, connect=20)
    limits = httpx.Limits(max_connections=4, max_keepalive_connections=2)
    runs_dir = HERE / "runs" / (datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-benchmark")
    runs_dir.mkdir(parents=True)
    results = []
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + key,
                                          "Content-Type": "application/json"}, timeout=timeout,
                                 limits=limits) as client:
        for index in range(1, args.runs + 1):
            print(f"Starting Kimi trial {index}/{args.runs}", flush=True)
            result = await run_trial(client, url, args.model, args.thinking, args, index, runs_dir)
            results.append(result)
            print(f"  success={result['success']} time={result['wall_time_s']:.1f}s "
                  f"calls={result['tool_calls']} run={result['run']}", flush=True)
    durations = [item["wall_time_s"] for item in results]
    successes = [item for item in results if item["success"]]
    summary = {
        "schema_version": 1,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "agent": {"provider": args.provider, "model": args.model, "thinking": args.thinking,
                  "control": "Kimi selected every move via official Python MCP client; the scripted successful replay was not used"},
        "scene": {"product_name": "Nespresso Essenza Mini", "nominal_geometry": True,
                  "simulation_arm_error": 0, "pod_offset_cm": args.pod_offset, "cameras": args.cameras},
        "protocol": {"independent_runs": args.runs, "fresh_simulators": True,
                     "per_run_timeout_minutes": args.minutes, "tool_call_cap": MAX_TOOL_CALLS,
                     "success_requires": ["pod seated and in chamber", "lid locked", "held is null",
                                          "brew complete", "cup 120 ml"]},
        "results": results,
        "aggregate": {"successes": len(successes), "trials": len(results),
                      "success_rate": round(len(successes) / len(results), 4) if results else 0,
                      "wall_time_all_runs": mean_median_max(durations),
                      "wall_time_successful_runs": mean_median_max([r["wall_time_s"] for r in successes])},
        "scripted_baseline": scripted_baseline(),
        "limitations": ["Small repeatability sample, not a statistical reliability estimate",
                        "Same nominal scene in each run; no collision/force/thermal validation",
                        "Wall time includes model inference, MCP operations, image transfer, and simulator startup"],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"aggregate": summary["aggregate"], "output": str(args.output)}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--minutes", type=float, default=8)
    parser.add_argument("--request-timeout", type=float, default=120)
    parser.add_argument("--provider", default="privatemind")
    parser.add_argument("--model", default="kimi-k3-1-pro")
    parser.add_argument("--thinking", default="high")
    parser.add_argument("--cameras", default="corner,top")
    parser.add_argument("--pod-offset", default="0,0")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parsed = parser.parse_args()
    if parsed.runs < 1 or parsed.minutes <= 0:
        parser.error("--runs must be positive and --minutes greater than zero")
    asyncio.run(main(parsed))
