#!/usr/bin/env python3
"""
Extract robot arm trajectories from:
  1. Claude Code session traces (~/.claude/projects/<repo-slug>/*.jsonl)
  2. Arm Console run traces (arm-console/data/runs/*.json)

Saves extracted JPEG images into trace-viewer/images/ and writes trace-viewer/data.js
for the standalone HTML trajectory visualizer.
"""

import base64
import glob
import json
import os
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = Path(__file__).resolve().parent
IMG_DIR = OUT_DIR / "images"
IMG_DIR.mkdir(parents=True, exist_ok=True)

CLAUDE_PROJECT_SLUG = "-" + str(ROOT).lstrip("/").replace("/", "-")
CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects" / CLAUDE_PROJECT_SLUG
ARM_CONSOLE_RUNS = sorted(glob.glob(str(ROOT / "arm-console/data/runs/*.json")))


def find_claude_traces():
    """Return all Claude Code session JSONL files in the current repo's project directory, oldest first."""
    if not CLAUDE_PROJECTS_DIR.exists():
        return []
    return sorted(CLAUDE_PROJECTS_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)

SERVO_NAMES = {
    1: "gripper",
    2: "wrist_roll",
    3: "wrist_pitch",
    4: "elbow",
    5: "shoulder",
    6: "base",
}


def parse_iso(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def extract_servos_from_text(text):
    """Best-effort extraction of the latest 6-servo state dict {1..6: int} from tool output text."""
    if not text:
        return None

    # 1) Try JSON parsing (arm-console arm_status / move_servos results)
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            if "servos" in obj and isinstance(obj["servos"], list):
                res = {}
                for s in obj["servos"]:
                    sid = s.get("id")
                    pos = s.get("position")
                    if sid in SERVO_NAMES and isinstance(pos, (int, float)):
                        res[int(sid)] = int(round(pos))
                if len(res) >= 4:
                    return res
            for key in ("positions_after", "positions", "after", "current"):
                if key in obj and isinstance(obj[key], dict):
                    res = {}
                    for k, v in obj[key].items():
                        try:
                            ik = int(k)
                            if ik in SERVO_NAMES and isinstance(v, (int, float)):
                                res[ik] = int(round(v))
                        except Exception:
                            pass
                    if len(res) >= 4:
                        return res
            if "results" in obj and isinstance(obj["results"], list):
                for item in reversed(obj["results"]):
                    if isinstance(item, dict) and isinstance(item.get("positions_after"), dict):
                        res = {}
                        for k, v in item["positions_after"].items():
                            try:
                                ik = int(k)
                                if ik in SERVO_NAMES and isinstance(v, (int, float)):
                                    res[ik] = int(round(v))
                            except Exception:
                                pass
                        if len(res) >= 4:
                            return res
    except Exception:
        pass

    # 2) Look for Python dict literals like {1: 489, 2: 501, 3: 53, 4: 319, 5: 299, 6: 502}
    # Take the LAST complete 6-servo dict in the text (usually positions_after)
    dict_matches = re.findall(r"\{[^{}]*1\s*:\s*\d+[^{}]*6\s*:\s*\d+[^{}]*\}", text)
    if dict_matches:
        last = dict_matches[-1]
        res = {}
        for m in re.finditer(r"['\"]?([1-6])['\"]?\s*:\s*(\d+)", last):
            res[int(m.group(1))] = int(m.group(2))
        if len(res) >= 4:
            return res

    # 3) Look for `servo 1   345 units` lines
    res = {}
    for m in re.finditer(r"servo\s+([1-6])\s+(\d+)\s+units", text):
        res[int(m.group(1))] = int(m.group(2))
    if len(res) >= 4:
        return res

    return None


def save_b64_image(b64_str, prefix, idx):
    """Decode base64 (with or without data URL header) and save as file. Returns relative path."""
    ext = "jpg"
    if b64_str.startswith("data:"):
        header, b64_str = b64_str.split(",", 1)
        if "png" in header:
            ext = "png"
        elif "webp" in header:
            ext = "webp"
    fname = f"{prefix}_{idx:03d}.{ext}"
    fpath = IMG_DIR / fname
    raw = base64.b64decode(b64_str)
    fpath.write_bytes(raw)
    return f"images/{fname}"


def classify_step(tool_name, desc, cmd, has_img, is_error, servos):
    if is_error:
        return "error"
    if has_img or tool_name in ("look", "camera_look", "mcp__xarm1s__look", "Read"):
        return "vision"
    if tool_name in ("Agent", "SendMessage", "mcp__xarm1s__dry_run_plan"):
        return "analysis"
    low = f"{tool_name or ''} {desc or ''} {cmd or ''}".lower()
    if tool_name in (
        "move_servos", "move", "grasp", "open_gripper", "close_gripper",
        "mcp__xarm1s__move_servos", "mcp__xarm1s__move_servo",
        "mcp__xarm1s__nudge_servo", "mcp__xarm1s__run_plan", "mcp__xarm1s__grasp",
        "mcp__xarm1s__go_to_pose",
    ):
        return "move"
    if any(w in low for w in ("arm.move", "move_servos", "lower", "sweep", "lift", "nudge", "turn", "grip", "align", "hover", "pull", "raise", "swing")):
        return "move"
    if any(w in low for w in ("fit ", "model", "geometry", "zoom", "crop", "sheet")):
        return "analysis"
    if tool_name in ("arm_status", "mcp__xarm1s__arm_status", "mcp__xarm1s__recent_actions", "mcp__xarm1s__list_poses") or "status" in low or "read positions" in low:
        return "status"
    return "action"


def format_claude_tool_title(tname, tinp):
    if tname == "Bash":
        return (tinp.get("description", "") or "Run command"), tinp.get("command", "")
    if tname == "Read":
        fp = tinp.get("file_path", "")
        return f"Inspect {os.path.basename(fp)}", fp
    if tname == "Agent":
        st = tinp.get("subagent_type", "subagent")
        desc = tinp.get("description", "")
        return f"Spawn {st}: {desc}" if desc else f"Spawn {st}", json.dumps(tinp, indent=2)
    if tname == "mcp__xarm1s__run_plan":
        plan_steps = tinp.get("steps") or []
        start_at = tinp.get("start_at", 0)
        max_steps = tinp.get("max_steps") or len(plan_steps)
        chunk = plan_steps[start_at:start_at + max_steps]
        if len(chunk) == 1 and isinstance(chunk[0], dict):
            s0 = chunk[0]
            sid = s0.get("id", f"#{start_at}")
            act = s0.get("action", "step")
            if act == "move" and isinstance(s0.get("targets"), dict):
                tstr = ", ".join(f"{k}→{v}" for k, v in s0["targets"].items())
                return f"Plan {sid} (move): {tstr}", json.dumps(tinp, indent=2)
            if act == "nudge":
                return f"Plan {sid} (nudge): s{s0.get('servo_id')} {s0.get('delta'):+d}", json.dumps(tinp, indent=2)
            return f"Plan {sid} ({act})", json.dumps(tinp, indent=2)
        return f"Run plan ({len(chunk)} steps from #{start_at})", json.dumps(tinp, indent=2)
    if tname == "mcp__xarm1s__look":
        parts = []
        if tinp.get("camera_index") is not None:
            parts.append(f"cam {tinp['camera_index']}")
        if tinp.get("crop"):
            parts.append(f"crop")
        if tinp.get("zoom"):
            parts.append(f"{tinp['zoom']}x")
        if tinp.get("grid"):
            parts.append("grid")
        if tinp.get("save_as"):
            parts.append(tinp["save_as"])
        suffix = f" ({', '.join(parts)})" if parts else ""
        return f"Camera look{suffix}", json.dumps(tinp, indent=2)
    if tname == "mcp__xarm1s__nudge_servo":
        sid = tinp.get("servo_id")
        delta = tinp.get("delta")
        return f"Nudge servo {sid} ({delta:+d})" if isinstance(delta, (int, float)) else "Nudge servo", json.dumps(tinp, indent=2)
    if tname and tname.startswith("mcp__xarm1s__"):
        short = tname.replace("mcp__xarm1s__", "")
        return short.replace("_", " ").capitalize(), json.dumps(tinp, indent=2)
    return (tname or "tool"), json.dumps(tinp, indent=2)


def parse_claude_code_segment(lines, start_idx, end_idx, traj_id, title, subtitle, outcome, summary_note, source="Claude Code CLI"):
    """Parse a slice of Claude Code JSONL lines into a clean list of trajectory steps."""
    # First map tool_use_id -> tool_result
    results_by_id = {}
    img_counter = 0

    for i in range(start_idx, min(end_idx, len(lines))):
        obj = lines[i]
        if obj.get("type") == "user":
            content = obj.get("message", {}).get("content")
            if isinstance(content, list):
                for c in content:
                    if c.get("type") == "tool_result":
                        tid = c.get("tool_use_id")
                        is_err = bool(c.get("is_error"))
                        rc = c.get("content")
                        txt_parts = []
                        imgs = []
                        if isinstance(rc, str):
                            txt_parts.append(rc)
                        elif isinstance(rc, list):
                            for item in rc:
                                if item.get("type") == "text":
                                    txt_parts.append(item.get("text", ""))
                                elif item.get("type") == "image":
                                    src = item.get("source", {})
                                    data = src.get("data", "")
                                    if data:
                                        img_counter += 1
                                        rel = save_b64_image(data, traj_id, img_counter)
                                        imgs.append(rel)
                        results_by_id[tid] = {
                            "text": "\n".join(txt_parts).strip(),
                            "images": imgs,
                            "isError": is_err,
                            "at": obj.get("timestamp"),
                        }

    steps = []
    pending_thinking = []
    pending_text = []
    user_prompts = []

    for i in range(start_idx, min(end_idx, len(lines))):
        obj = lines[i]
        t = obj.get("type")
        ts = obj.get("timestamp")
        content = obj.get("message", {}).get("content")

        if t == "user":
            texts = []
            if isinstance(content, str):
                texts.append(content.strip())
            elif isinstance(content, list):
                for c in content:
                    if c.get("type") == "text":
                        texts.append(c.get("text", "").strip())
            for txt in texts:
                if not txt or txt.startswith("<"):
                    continue
                if "<agent-message" in txt:
                    m_from = re.search(r'from="([^"]+)"', txt)
                    aid = m_from.group(1)[:8] if m_from else "subagent"
                    clean = re.sub(r"^Another Claude session sent a message:\s*", "", txt)
                    clean = re.sub(r"</?agent-message[^>]*>", "", clean).strip()
                    steps.append({
                        "kind": "step",
                        "category": "analysis",
                        "at": ts,
                        "title": f"Subagent report ({aid})",
                        "text": clean[:4000],
                        "thinking": "",
                        "tool": "subagent_report",
                        "toolInput": None,
                        "toolOutput": "",
                        "images": [],
                        "servos": None,
                        "isError": False,
                    })
                else:
                    # Clean /arm-task skill header if present
                    m_goal = re.search(r"Goal from the user:\s*(.+)", txt)
                    display_txt = f"/arm-task {m_goal.group(1).strip()}" if m_goal else txt
                    user_prompts.append(display_txt)
                    steps.append({
                        "kind": "user",
                        "category": "user",
                        "at": ts,
                        "title": "User Prompt",
                        "text": display_txt,
                        "thinking": "",
                        "tool": None,
                        "toolInput": None,
                        "toolOutput": "",
                        "images": [],
                        "servos": None,
                        "isError": False,
                    })

        elif t == "assistant" and isinstance(content, list):
            for c in content:
                ct = c.get("type")
                if ct == "thinking":
                    th = c.get("thinking", "").strip()
                    if th:
                        pending_thinking.append(th)
                elif ct == "text":
                    tx = c.get("text", "").strip()
                    if tx:
                        pending_text.append(tx)
                elif ct == "tool_use":
                    tid = c.get("id")
                    tname = c.get("name")
                    tinp = c.get("input", {})
                    res = results_by_id.get(tid, {"text": "", "images": [], "isError": False, "at": ts})

                    desc, cmd_str = format_claude_tool_title(tname, tinp)

                    servos = extract_servos_from_text(res["text"])
                    cat = classify_step(tname, desc, cmd_str, bool(res["images"]), res["isError"], servos)

                    # Merge Read-image immediately after a Bash step? No, keeping as its own step
                    # makes the vision->think->act rhythm super clear!
                    steps.append({
                        "kind": "step",
                        "category": cat,
                        "at": res.get("at") or ts,
                        "title": desc,
                        "text": "\n\n".join(pending_text).strip(),
                        "thinking": "\n\n".join(pending_thinking).strip(),
                        "tool": tname,
                        "toolInput": cmd_str,
                        "toolOutput": res["text"][:4000],
                        "images": res["images"],
                        "servos": servos,
                        "isError": res["isError"],
                    })
                    pending_thinking = []
                    pending_text = []

    # Flush any final assistant summary text
    if pending_text or pending_thinking:
        steps.append({
            "kind": "result",
            "category": "result",
            "at": lines[min(end_idx - 1, len(lines) - 1)].get("timestamp"),
            "title": "Final Summary",
            "text": "\n\n".join(pending_text).strip(),
            "thinking": "\n\n".join(pending_thinking).strip(),
            "tool": None,
            "toolInput": None,
            "toolOutput": "",
            "images": [],
            "servos": None,
            "isError": False,
        })

    # Compute duration
    times = [parse_iso(s["at"]) for s in steps if parse_iso(s["at"]) is not None]
    duration_sec = int(max(times) - min(times)) if len(times) >= 2 else 0

    return {
        "id": traj_id,
        "source": source,
        "model": "Opus 5.5",
        "title": title,
        "subtitle": subtitle,
        "prompt": " → ".join(user_prompts[:2]) if user_prompts else subtitle,
        "outcome": outcome,
        "summaryNote": summary_note,
        "createdAt": steps[0]["at"] if steps else None,
        "durationSec": duration_sec,
        "costUsd": None,
        "steps": steps,
    }


def parse_arm_console_run(path, idx_num):
    with open(path) as f:
        d = json.load(f)

    traj_id = f"ac-{idx_num}-{d['id'][:8]}"
    events = d.get("events", [])
    img_counter = 0

    # Map toolUseId -> tool_result
    results_by_id = {}
    for e in events:
        if e.get("kind") == "tool_result":
            tid = e.get("toolUseId")
            imgs = []
            for img_str in e.get("images", []):
                if isinstance(img_str, str) and img_str:
                    img_counter += 1
                    imgs.append(save_b64_image(img_str, traj_id, img_counter))
            results_by_id[tid] = {
                "text": e.get("text", ""),
                "images": imgs,
                "isError": bool(e.get("isError")),
                "at": e.get("at"),
            }

    steps = [
        {
            "kind": "user",
            "category": "user",
            "at": d.get("createdAt"),
            "title": "Task Prompt",
            "text": d.get("prompt", ""),
            "thinking": "",
            "tool": None,
            "toolInput": None,
            "toolOutput": "",
            "images": [],
            "servos": None,
            "isError": False,
        }
    ]

    pending_thinking = []
    pending_text = []
    model_name = "Claude"
    final_result_text = ""

    for e in events:
        k = e.get("kind")
        if k == "status":
            m = re.search(r"\(([^)]+)\)", e.get("text", ""))
            if m:
                model_name = m.group(1)
        elif k == "thinking":
            th = e.get("text", "").strip()
            if th:
                pending_thinking.append(th)
        elif k == "text":
            tx = e.get("text", "").strip()
            if tx:
                pending_text.append(tx)
        elif k == "tool_call":
            tid = e.get("toolUseId")
            tname = e.get("tool", "tool")
            tinp = e.get("input", {})
            res = results_by_id.get(tid, {"text": "", "images": [], "isError": False, "at": e.get("at")})

            # Build readable title
            if tname == "move_servos" and isinstance(tinp, dict):
                moves = tinp.get("moves") or tinp.get("positions") or tinp
                if isinstance(moves, dict):
                    parts = [f"{k}→{v}" for k, v in moves.items() if k != "duration_ms"]
                    title = "Move: " + ", ".join(parts[:6])
                else:
                    title = "Move servos"
            elif tname in ("look", "camera_look"):
                title = "Camera look"
                if isinstance(tinp, dict) and tinp.get("crop"):
                    title += f" (crop {tinp['crop']})"
            elif tname == "arm_status":
                title = "Read arm status"
            else:
                title = tname

            servos = extract_servos_from_text(res["text"])
            cat = classify_step(tname, title, json.dumps(tinp), bool(res["images"]), res["isError"], servos)

            steps.append({
                "kind": "step",
                "category": cat,
                "at": res.get("at") or e.get("at"),
                "title": title,
                "text": "\n\n".join(pending_text).strip(),
                "thinking": "\n\n".join(pending_thinking).strip(),
                "tool": tname,
                "toolInput": json.dumps(tinp, indent=2),
                "toolOutput": res["text"][:4000],
                "images": res["images"],
                "servos": servos,
                "isError": res["isError"],
            })
            pending_thinking = []
            pending_text = []
        elif k == "result":
            final_result_text = e.get("text", "").strip()
            steps.append({
                "kind": "result",
                "category": "result",
                "at": e.get("at"),
                "title": "Final Outcome",
                "text": final_result_text or "\n\n".join(pending_text).strip(),
                "thinking": "\n\n".join(pending_thinking).strip(),
                "tool": None,
                "toolInput": None,
                "toolOutput": "",
                "images": [],
                "servos": None,
                "isError": not e.get("ok", True),
            })
            pending_thinking = []
            pending_text = []

    if pending_text or pending_thinking:
        steps.append({
            "kind": "result",
            "category": "result",
            "at": d.get("finishedAt"),
            "title": "Stopped",
            "text": "\n\n".join(pending_text).strip() or "Run stopped by user.",
            "thinking": "\n\n".join(pending_thinking).strip(),
            "tool": None,
            "toolInput": None,
            "toolOutput": "",
            "images": [],
            "servos": None,
            "isError": False,
        })

    t0 = parse_iso(d.get("createdAt"))
    t1 = parse_iso(d.get("finishedAt"))
    duration_sec = int(t1 - t0) if (t0 and t1) else 0

    status = d.get("status", "unknown")
    # Check if the model actually reported failure in final text even when status=="succeeded"
    outcome = status
    if status == "succeeded" and "couldn't" in final_result_text.lower():
        outcome = "partial / failed grasp"

    return {
        "id": traj_id,
        "source": "Arm Console (MCP)",
        "model": model_name,
        "title": d.get("prompt", "Untitled Run"),
        "subtitle": f"MCP tool loop · {len(steps)-1} steps",
        "prompt": d.get("prompt", ""),
        "outcome": outcome,
        "summaryNote": final_result_text[:280] if final_result_text else f"Status: {status}",
        "createdAt": d.get("createdAt"),
        "durationSec": duration_sec,
        "costUsd": d.get("costUsd"),
        "steps": steps,
    }


def parse_arm_task_session(path, idx_num):
    """Auto-parse a Claude Code session that uses /arm-task or mcp__xarm1s__ movement tools."""
    with open(path) as f:
        lines = [json.loads(l) for l in f]

    # Detect whether this session actually moved the arm via mcp__xarm1s__
    arm_tools = 0
    goal = None
    first_arm_idx = None
    last_arm_idx = None

    for i, obj in enumerate(lines):
        t = obj.get("type")
        content = obj.get("message", {}).get("content")
        if t == "user":
            txt = ""
            if isinstance(content, str):
                txt = content
            elif isinstance(content, list):
                txt = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
            if goal is None:
                m = re.search(r"Goal from the user:\s*(.+)", txt)
                if m:
                    goal = m.group(1).strip()
                    if first_arm_idx is None:
                        first_arm_idx = i
        elif t == "assistant" and isinstance(content, list):
            for c in content:
                if c.get("type") == "tool_use":
                    name = c.get("name", "")
                    if name.startswith("mcp__xarm1s__") and name != "mcp__xarm1s__look":
                        arm_tools += 1
                        if first_arm_idx is None:
                            first_arm_idx = max(0, i - 5)
                        last_arm_idx = i

    if arm_tools < 2:
        return None

    # Extend end_idx past the final assistant summary following the last arm tool call
    end_idx = len(lines)
    if last_arm_idx is not None:
        for j in range(last_arm_idx + 1, len(lines)):
            obj = lines[j]
            if obj.get("type") == "user":
                content = obj.get("message", {}).get("content")
                if isinstance(content, str) and not content.startswith("<") and "<agent-message" not in content:
                    end_idx = j
                    break
                if isinstance(content, list):
                    for c in content:
                        if c.get("type") == "text":
                            tx = c.get("text", "")
                            if tx and not tx.startswith("<") and "<agent-message" not in tx:
                                end_idx = j
                                break
                    if end_idx != len(lines):
                        break

    title_goal = goal or "Arm Task Run"
    # Extract final assistant summary text for summaryNote / outcome
    final_summary = ""
    for j in range(end_idx - 1, first_arm_idx or 0, -1):
        obj = lines[j]
        if obj.get("type") == "assistant":
            content = obj.get("message", {}).get("content")
            if isinstance(content, list):
                txts = [c.get("text", "").strip() for c in content if c.get("type") == "text" and c.get("text", "").strip()]
                if txts:
                    final_summary = "\n".join(txts)
                    break

    outcome = "succeeded"
    low_sum = final_summary.lower()
    if any(w in low_sum for w in ("couldn't", "failed", "could not", "aborted", "stopped")):
        outcome = "partial / failed"

    return parse_claude_code_segment(
        lines,
        first_arm_idx or 0,
        end_idx,
        traj_id=f"sp-{idx_num}-{path.stem[:8]}",
        title=f"{idx_num}. {title_goal}",
        subtitle="Subagent planner (/arm-task) · scene-analyst → planners → critic → chunked run_plan",
        outcome=outcome,
        summary_note=final_summary[:320] if final_summary else "Subagent-planned arm task run.",
        source="Claude Code (Subagent Planner)",
    )


def main():
    trajectories = []
    claude_traces = find_claude_traces()

    # 1. Parse original manual CLI session (if present)
    orig_trace = next((p for p in claude_traces if p.stem.startswith("6da652a4")), None)
    if orig_trace and orig_trace.exists():
        with open(orig_trace) as f:
            lines = [json.loads(l) for l in f]

        trajectories.append(
            parse_claude_code_segment(
                lines, 296, 412,
                traj_id="cc-1-bt-gripper",
                title="1. Bluetooth Bring-up & Gripper Test",
                subtitle="First Bluetooth connection, base nudge, and gripper open/close check",
                outcome="succeeded",
                summary_note="Connected over Bluetooth, verified base rotation (30 units) and gripper motion (60 units each way) with before/after photos.",
            )
        )
        trajectories.append(
            parse_claude_code_segment(
                lines, 412, 885,
                traj_id="cc-2-drag-charger",
                title="2. Move the Charging Cube (Front Camera)",
                subtitle="Single front-facing camera · kinematics fitting · sideways sweep",
                outcome="dragged charger",
                summary_note="Front-facing camera gave no depth; the fitted geometry model was ~6 cm off in reach. Ended up lowering to the table and sweeping sideways to drag the charger.",
            )
        )
        trajectories.append(
            parse_claude_code_segment(
                lines, 962, 1268,
                traj_id="cc-3-pickup-raise",
                title="3. Pick Up Charger & Raise Highest (Side View)",
                subtitle="Side-on camera · zoomed crops · grasp verification & full lift",
                outcome="succeeded",
                summary_note="With the side-on camera and zoomed crops, aligned gripper over the white charger, closed to ~600 (detecting stall), and lifted it cleanly to max height.",
            )
        )

    # 2. Parse Arm Console runs, sorted chronologically
    ac_runs = []
    for i, rp in enumerate(ARM_CONSOLE_RUNS, 1):
        ac_runs.append(parse_arm_console_run(rp, i))
    ac_runs.sort(key=lambda r: r.get("createdAt") or "")
    for r in ac_runs:
        r["title"] = f"{len(trajectories) + 1}. {r['title']}"
        trajectories.append(r)

    # 3. Auto-discover any newer Claude Code /arm-task / subagent-planning sessions
    for p in claude_traces:
        if orig_trace and p == orig_trace:
            continue
        parsed = parse_arm_task_session(p, len(trajectories) + 1)
        if parsed:
            trajectories.append(parsed)

    # Attach summary stats to each trajectory
    for tr in trajectories:
        imgs = sum(len(s["images"]) for s in tr["steps"])
        moves = sum(1 for s in tr["steps"] if s["category"] == "move")
        errs = sum(1 for s in tr["steps"] if s["isError"])
        servo_pts = sum(1 for s in tr["steps"] if s["servos"])
        tr["stats"] = {
            "steps": len(tr["steps"]),
            "images": imgs,
            "moves": moves,
            "errors": errs,
            "servoPoints": servo_pts,
        }

    out_js = OUT_DIR / "data.js"
    out_js.write_text("window.TRAJECTORIES = " + json.dumps(trajectories) + ";\n", encoding="utf-8")

    print(f"Wrote {out_js} ({out_js.stat().st_size / 1024:.1f} KB)")
    for tr in trajectories:
        print(f"  - {tr['title']} [{tr['source']}] | {tr['stats']} | {tr['durationSec']}s | outcome={tr['outcome']}")


if __name__ == "__main__":
    main()
