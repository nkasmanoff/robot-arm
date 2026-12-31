# Perception Service Architecture for xArm 1S Desk Assistant

## Overview
Edge-first perception with Moondream2 for promptable object detection. Claude only sees compact scene summaries, not raw frames.

```mermaid
flowchart LR
    CAM[Mac Camera]
    CAM --> PERC[Perception Service]
    
    PERC --> MD[Moondream2\nPromptable VLM]
    PERC --> TRACK[Object Tracker\nByteTrack/OC-SORT]
    PERC --> MEM[Scene Memory\nSQLite/JSON]
    PERC --> HAND[Hand/Person Detector\nMediaPipe]
    
    MD --> DETECT[Detections\nclass, bbox_px, caption]
    TRACK --> TRACKED[Tracked Objects\nid, bbox, stable]
    HAND --> SAFE[Safety Signal]
    
    MEM --> SUMMARY[Scene Summary JSON]
    SUMMARY --> ORCH[Orchestrator\nClaude Code + Agents]
    
    ORCH --> PLANNER[arm-planner / plan-critic]
    PLANNER --> MCP[xarm1s MCP Server]
    MCP --> ARM[xArm 1S]
    MCP --> CAM
    
    ARM --> FEEDBACK[Joint Positions]
    FEEDBACK --> PERC
    
    ORCH --> VERIF[step-verifier]
    VERIF --> SUMMARY
    
    SAFE --> HOLD[hold_position\nemergency stop]
```

## Data Flow

### 1. Capture
* Mac camera opens only while taking a picture via `look`.
* Perception Service maintains a low-rate preview stream for change detection.

### 2. Promptable Detection with Moondream2
* Moondream2 runs locally on Mac. It accepts natural language prompts.
* Prompts are generated from task bundle: `pen`, `phone`, `mug`, `envelope`, `trash`, etc.
* Output per prompt: object presence, bbox in pixel coords, short caption.
* No full-image captioning to Claude.

### 3. Tracking & State
* Tracker assigns stable IDs across frames.
* Scene Memory stores last known bbox, last successful grasp pose, and home station mapping.
* Hand/Person Detector runs in parallel. If a hand enters workspace → immediate `hold_position`.

### 4. Summary to Orchestrator
The service publishes a compact summary:
```json
{
  "timestamp": "...",
  "objects": [
    {"id":"pen_1","class":"pen","bbox":[x0,y0,x1,y1],"centroid":[cx,cy],"stable":true}
  ],
  "safety": {"person_near": false},
  "diff_since_last": ["added phone_1", "removed pen_2"]
}
```
Claude receives text only. No images unless verification is ambiguous.

### 5. Planning & Execution
* Orchestrator runs `scene-analyst → arm-planner x2-3 → plan-critic → run_plan` with the summary.
* MCP server is sole movement authority. Subagents remain read-only.
* After each chunk, `snapshots=true` and `step-verifier` compare before/after crops.

### 6. Feedback Loop
* Joint positions from `arm_status` feed back to Perception Service to update reachable region estimates.
* Successful pick-place trajectories are cached: `class + target_pose → pose sequence`.

## Why Moondream2
* Promptable: detect on the fly without retraining for new desk items.
* Small, runs locally on Mac CPU/GPU.
* Returns bbox + caption, enough for scene graph construction.
* Cheaper and faster than sending frames to Claude for classification.

## Performance Targets
* Detection: ~2-5 FPS on Mac for 3-5 prompts per frame.
* Tracker: 10-15 FPS for stable IDs.
* Orchestrator calls: 1 per chunk, not per frame.
* Visual verification only on chunk boundaries.

## Safety
* Hand detection → immediate `hold_position`.
* All plans run through `dry_run_plan` with calibrated limits.
* Visual verification mandatory after each chunk.
```

## Components to implement
* `perception_service/`:
  * `camera_client.py` – wraps `look` API
  * `moondream_client.py` – loads Moondream2, runs prompted detection
  * `tracker.py` – ByteTrack wrapper
  * `scene_memory.py` – SQLite store
  * `safety_monitor.py` – MediaPipe hand detection
  * `publisher.py` – emits JSON summaries to orchestrator
* Integration point: replace `scene-analyst` image input with `scene_summary.json`

This keeps Claude for high-level planning while perception stays fast, local, and cheap.
