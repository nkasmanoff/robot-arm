#!/usr/bin/env python3
"""
Render an annotated MP4 video of a trajectory from trace-viewer/data.js.

Usage:
  xarm1s-agent/.venv/bin/python trace-viewer/make_video.py [traj_id_or_index] [output.mp4]
"""

import json
import sys
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

OUT_DIR = Path(__file__).resolve().parent
ROOT = OUT_DIR.parent
DATA_JS = OUT_DIR / "data.js"

W, H = 1280, 760
TOP_H = 68
BOT_H = 104
MID_H = H - TOP_H - BOT_H
FPS = 30

# BGR colors
BG = (20, 14, 11)
PANEL = (34, 23, 18)
BORDER = (66, 46, 36)
TEXT = (245, 236, 230)
MUTED = (180, 155, 139)
ACCENT = (250, 165, 96)
GREEN = (153, 211, 52)
AMBER = (36, 191, 251)

SERVO_SPEC = [
    (1, "1:grip",   (36, 191, 251)),
    (2, "2:w_roll", (184, 163, 148)),
    (3, "3:w_ptch", (191, 212, 45)),
    (4, "4:elbow",  (250, 165, 96)),
    (5, "5:shldr",  (250, 139, 167)),
    (6, "6:base",   (182, 114, 244)),
]


def load_trajectories():
    raw = DATA_JS.read_text(encoding="utf-8")
    prefix = "window.TRAJECTORIES = "
    assert raw.startswith(prefix), "Unexpected data.js format"
    body = raw[len(prefix):].rstrip().rstrip(";")
    return json.loads(body)


def fmt_elapsed(t0, t1):
    if not t0 or not t1:
        return "+00:00"
    try:
        dt0 = datetime.fromisoformat(t0.replace("Z", "+00:00"))
        dt1 = datetime.fromisoformat(t1.replace("Z", "+00:00"))
        sec = max(0, int((dt1 - dt0).total_seconds()))
        return f"+{sec // 60:02d}:{sec % 60:02d}"
    except Exception:
        return "+00:00"


def render_frame(traj, step_idx, photo_num, total_photos, img_path, last_action, servos):
    canvas = np.zeros((H, W, 3), dtype=np.uint8)
    canvas[:] = BG

    # Top bar
    cv2.rectangle(canvas, (0, 0), (W, TOP_H), PANEL, -1)
    cv2.line(canvas, (0, TOP_H), (W, TOP_H), BORDER, 1)

    title = f"xArm 1S  |  {traj['title']}"
    if len(title) > 68:
        title = title[:65] + "..."
    cv2.putText(canvas, title, (22, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.72, TEXT, 2, cv2.LINE_AA)

    sub = f"{traj.get('source', '')}  |  Outcome: {traj.get('outcome', '')}"
    cv2.putText(canvas, sub, (22, 54), cv2.FONT_HERSHEY_SIMPLEX, 0.48, GREEN if traj.get("outcome") == "succeeded" else AMBER, 1, cv2.LINE_AA)

    step = traj["steps"][step_idx]
    elapsed = fmt_elapsed(traj.get("createdAt"), step.get("at"))
    right_info = f"Frame {photo_num}/{total_photos}  |  Step {step_idx + 1}/{len(traj['steps'])}  |  {elapsed}"
    (tw, _), _ = cv2.getTextSize(right_info, cv2.FONT_HERSHEY_SIMPLEX, 0.56, 1)
    cv2.putText(canvas, right_info, (W - tw - 22, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.56, TEXT, 1, cv2.LINE_AA)

    # Middle camera image (letterboxed)
    im = cv2.imread(str(OUT_DIR / img_path))
    if im is not None:
        ih, iw = im.shape[:2]
        pad = 12
        avail_w = W - 2 * pad
        avail_h = MID_H - 2 * pad
        scale = min(avail_w / iw, avail_h / ih)
        nw, nh = int(round(iw * scale)), int(round(ih * scale))
        resized = cv2.resize(im, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        x0 = (W - nw) // 2
        y0 = TOP_H + (MID_H - nh) // 2
        canvas[y0:y0 + nh, x0:x0 + nw] = resized
        cv2.rectangle(canvas, (x0 - 1, y0 - 1), (x0 + nw, y0 + nh), BORDER, 1)

    # Bottom HUD bar
    by = H - BOT_H
    cv2.rectangle(canvas, (0, by), (W, H), PANEL, -1)
    cv2.line(canvas, (0, by), (W, by), BORDER, 1)

    # Action caption
    caption = last_action or step.get("title", "")
    if len(caption) > 95:
        caption = caption[:92] + "..."
    cv2.putText(canvas, caption, (22, by + 28), cv2.FONT_HERSHEY_SIMPLEX, 0.58, TEXT, 1, cv2.LINE_AA)

    # 6-DOF Servo bars across bottom
    bar_y = by + 56
    col_w = (W - 44) // 6
    for idx, (sid, label, color) in enumerate(SERVO_SPEC):
        x = 22 + idx * col_w
        val = servos.get(str(sid)) if servos else None
        if val is None and servos:
            val = servos.get(sid)
        val_txt = str(val) if val is not None else "--"
        cv2.putText(canvas, f"{label}: {val_txt}", (x, bar_y), cv2.FONT_HERSHEY_SIMPLEX, 0.45, MUTED, 1, cv2.LINE_AA)
        track_y = bar_y + 10
        track_w = col_w - 22
        cv2.rectangle(canvas, (x, track_y), (x + track_w, track_y + 10), (50, 38, 30), -1)
        if val is not None:
            fill_w = int(track_w * max(0.0, min(1.0, val / 1000.0)))
            cv2.rectangle(canvas, (x, track_y), (x + fill_w, track_y + 10), color, -1)

    # Progress bar along very bottom
    prog = photo_num / max(1, total_photos)
    cv2.rectangle(canvas, (0, H - 5), (int(W * prog), H), ACCENT, -1)

    return canvas


def main():
    trajs = load_trajectories()
    arg = sys.argv[1] if len(sys.argv) > 1 else "-1"
    if arg.lstrip("-").isdigit():
        traj = trajs[int(arg)]
    else:
        matches = [t for t in trajs if arg in t["id"]]
        assert matches, f"No trajectory matching {arg}"
        traj = matches[0]

    out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else (ROOT / "recordings" / "charger_cube_on_coaster.mp4")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Collect every photo frame along with the latest move/action and servo readings up to that point
    frames_meta = []
    latest_servos = None
    latest_action = ""
    for i, s in enumerate(traj["steps"]):
        if s.get("servos"):
            latest_servos = s["servos"]
        if s.get("category") in ("move", "analysis", "user", "result"):
            latest_action = s.get("title", latest_action)
        if s.get("images"):
            for img in s["images"]:
                label = f"{latest_action}  ->  {s.get('title', '')}" if latest_action and latest_action != s.get("title") else s.get("title", "")
                frames_meta.append((i, img, label, dict(latest_servos) if latest_servos else None))

    assert frames_meta, "No images found in trajectory"

    # Try H.264 (avc1) first for QuickTime/macOS compatibility, fall back to mp4v
    writer = None
    for codec in ("avc1", "mp4v"):
        fourcc = cv2.VideoWriter_fourcc(*codec)
        w = cv2.VideoWriter(str(out_path), fourcc, FPS, (W, H))
        if w.isOpened():
            writer = w
            used_codec = codec
            break
    assert writer is not None, "Could not open cv2.VideoWriter"

    rendered = []
    total = len(frames_meta)
    for idx, (step_idx, img, label, servos) in enumerate(frames_meta, 1):
        rendered.append(render_frame(traj, step_idx, idx, total, img, label, servos))

    hold_frames = int(0.85 * FPS)
    fade_frames = int(0.15 * FPS)
    final_hold = int(2.5 * FPS)

    for i, fr in enumerate(rendered):
        n_hold = final_hold if i == len(rendered) - 1 else hold_frames
        for _ in range(n_hold):
            writer.write(fr)
        if i < len(rendered) - 1:
            nxt = rendered[i + 1]
            for f in range(1, fade_frames + 1):
                alpha = f / (fade_frames + 1)
                blend = cv2.addWeighted(fr, 1.0 - alpha, nxt, alpha, 0.0)
                writer.write(blend)

    writer.release()
    dur_s = (len(rendered) - 1) * (hold_frames + fade_frames) / FPS + final_hold / FPS
    print(f"Wrote {out_path} ({out_path.stat().st_size / (1024*1024):.2f} MB, {dur_s:.1f}s, {total} frames, codec={used_codec})")


if __name__ == "__main__":
    main()
