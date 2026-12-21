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


def find_claude_trace():
    """Find the largest Claude Code session trace in the current repo's project directory."""
    if not CLAUDE_PROJECTS_DIR.exists():
        return None
    candidates = sorted(CLAUDE_PROJECTS_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_size, reverse=True)
    return candidates[0] if candidates else None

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
    low = f"{tool_name or ''} {desc or ''} {cmd or ''}".lower()
    if tool_name in ("move_servos", "move", "grasp", "open_gripper", "close_gripper", "mcp__xarm1s__move_servos"):
        return "move"
    if any(w in low for w in ("arm.move", "move_servos", "lower", "sweep", "lift", "nudge", "turn", "grip", "align", "hover", "pull", "raise", "swing")):
        return "move"
    if any(w in low for w in ("fit ", "model", "geometry", "zoom", "crop", "sheet")):
        return "analysis"
    if tool_name in ("arm_status", "mcp__xarm1s__arm_status") or "status" in low or "read positions" in low:
        return "status"
    return "action"


def parse_claude_code_segment(lines, start_idx, end_idx, traj_id, title, subtitle, outcome, summary_note):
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
            if isinstance(content, str) and not content.startswith("<"):
                user_prompts.append(content.strip())
                steps.append({
                    "kind": "user",
                    "category": "user",
                    "at": ts,
                    "title": "User Prompt",
                    "text": content.strip(),
                    "thinking": "",
                    "tool": None,
                    "toolInput": None,
                    "toolOutput": "",
                    "images": [],
                    "servos": None,
                    "isError": False,
                })
            elif isinstance(content, list):
                for c in content:
                    if c.get("type") == "text":
                        txt = c.get("text", "").strip()
                        if txt and not txt.startswith("<"):
                            user_prompts.append(txt)
                            steps.append({
                                "kind": "user",
                                "category": "user",
                                "at": ts,
                                "title": "User Prompt",
                                "text": txt,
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

                    desc = ""
                    cmd_str = ""
                    if tname == "Bash":
                        desc = tinp.get("description", "") or "Run command"
                        cmd_str = tinp.get("command", "")
                    elif tname == "Read":
                        fp = tinp.get("file_path", "")
                        desc = f"Inspect {os.path.basename(fp)}"
                        cmd_str = fp
                    else:
                        desc = tname
                        cmd_str = json.dumps(tinp, indent=2)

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
        "source": "Claude Code CLI",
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


def main():
    trajectories = []

    # 1. Parse Claude Code CLI session
    claude_trace = find_claude_trace()
    if claude_trace and claude_trace.exists():
        with open(claude_trace) as f:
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
    for i, r in enumerate(ac_runs, 4):
        r["title"] = f"{i}. {r['title']}"
        trajectories.append(r)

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
