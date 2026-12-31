"""Simple object tracker stub.

Replace with ByteTrack/OC-SORT for production.
"""
from typing import List, Dict, Any

class ObjectTracker:
    def __init__(self):
        self.next_id = 1
        self.tracks: Dict[int, Dict[str, Any]] = {}

    def update(self, detections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Assign stable IDs to detections based on IoU.
        Returns detections with added 'id' and 'stable' flag.
        """
        # Stub: assign new IDs each call
        tracked = []
        for det in detections:
            obj_id = self.next_id
            self.next_id += 1
            det_copy = dict(det)
            det_copy["id"] = f"{det_copy['class']}_{obj_id}"
            det_copy["stable"] = False
            tracked.append(det_copy)
        return tracked

    def get_tracks(self) -> List[Dict[str, Any]]:
        return list(self.tracks.values())
