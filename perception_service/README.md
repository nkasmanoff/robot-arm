# Perception Service

Edge-first perception for xArm 1S desk assistant.

## Components
* `config.py` – PerceptionConfig
* `moondream_client.py` – Moondream2 promptable detection stub
* `tracker.py` – Object tracking stub
* `scene_memory.py` – Persistent scene state and trajectory cache
* `safety_monitor.py` – Hand/person detection stub
* `publisher.py` – Compact JSON summaries for orchestrator
* `service.py` – Main orchestrator

## Usage
```python
from perception_service.service import PerceptionService
svc = PerceptionService()
svc.run_demo()
```

Replace stubs with real Moondream2 loading, MediaPipe safety, and ByteTrack.

The service publishes `/tmp/xarm_scene_summary.json` which the orchestrator can poll.
