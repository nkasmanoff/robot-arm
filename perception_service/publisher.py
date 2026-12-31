"""Publish compact scene summaries for orchestrator."""
import json
from typing import List, Dict, Any
from datetime import datetime

class ScenePublisher:
    def __init__(self, output_path: str = "/tmp/xarm_scene_summary.json"):
        self.output_path = output_path
        self.last_objects = {}

    def publish(self, objects: List[Dict[str, Any]], safety: Dict[str, Any]) -> Dict[str, Any]:
        summary = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "objects": objects,
            "safety": safety,
            "diff_since_last": self._diff(objects)
        }
        with open(self.output_path, "w") as f:
            json.dump(summary, f, indent=2)
        self.last_objects = {o["id"]: o for o in objects}
        return summary

    def _diff(self, objects: List[Dict[str, Any]]) -> List[str]:
        current_ids = {o["id"] for o in objects}
        previous_ids = set(self.last_objects.keys())
        added = current_ids - previous_ids
        removed = previous_ids - current_ids
        diff = []
        for a in added:
            diff.append(f"added {a}")
        for r in removed:
            diff.append(f"removed {r}")
        return diff
