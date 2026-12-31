"""Scene memory for object persistence and trajectory caching."""
import json
from pathlib import Path
from typing import Dict, Any, List

class SceneMemory:
    def __init__(self, db_path: Path = Path.home() / ".xarm_agent" / "scene_memory.json"):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.data = {"objects": {}, "trajectories": {}}
        if self.db_path.exists():
            try:
                self.data = json.loads(self.db_path.read_text())
            except Exception:
                pass

    def save(self):
        self.db_path.write_text(json.dumps(self.data, indent=2))

    def update_objects(self, objects: List[Dict[str, Any]]):
        for obj in objects:
            obj_id = obj.get("id")
            if obj_id:
                self.data["objects"][obj_id] = obj

    def get_object(self, obj_id: str) -> Dict[str, Any]:
        return self.data["objects"].get(obj_id)

    def cache_trajectory(self, key: str, trajectory: List[Dict[str, Any]]):
        self.data["trajectories"][key] = trajectory
        self.save()

    def get_cached_trajectory(self, key: str) -> List[Dict[str, Any]]:
        return self.data["trajectories"].get(key)
