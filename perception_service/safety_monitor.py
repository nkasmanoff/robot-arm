"""Hand/person safety monitor stub."""
from typing import Dict, Any

class SafetyMonitor:
    def __init__(self, confidence_threshold: float = 0.6):
        self.threshold = confidence_threshold

    def check(self, image_bytes: bytes) -> Dict[str, Any]:
        """
        Run hand/person detection.
        Returns {"person_near": bool, "hand_detected": bool}
        """
        # TODO: MediaPipe Hands / Pose detection
        return {"person_near": False, "hand_detected": False}

    def should_hold(self, safety_state: Dict[str, Any]) -> bool:
        return safety_state.get("person_near") or safety_state.get("hand_detected")
