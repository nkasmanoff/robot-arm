"""Main perception service orchestrator."""
from .config import PerceptionConfig
from .moondream_client import MoondreamClient
from .tracker import ObjectTracker
from .scene_memory import SceneMemory
from .safety_monitor import SafetyMonitor
from .publisher import ScenePublisher

class PerceptionService:
    def __init__(self, config: PerceptionConfig = None):
        self.config = config or PerceptionConfig()
        self.moondream = MoondreamClient(self.config)
        self.tracker = ObjectTracker()
        self.memory = SceneMemory()
        self.safety = SafetyMonitor(self.config.safety_hand_confidence)
        self.publisher = ScenePublisher()

    def process_frame(self, image_bytes: bytes) -> dict:
        # Safety first
        safety_state = self.safety.check(image_bytes)

        # Detection
        detections = self.moondream.detect(image_bytes, self.config.prompts)

        # Tracking
        tracked = self.tracker.update(detections)

        # Memory update
        self.memory.update_objects(tracked)

        # Publish summary
        summary = self.publisher.publish(tracked, safety_state)

        # Emergency hold signal
        if self.safety.should_hold(safety_state):
            summary["emergency_hold"] = True

        return summary

    def run_demo(self):
        print("Perception service initialized.")
        print(f"Prompts: {self.config.prompts}")
        print("Stub mode: Moondream model not loaded. Replace moondream_client with real implementation.")
