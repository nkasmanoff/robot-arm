"""Pi-optimized perception service."""
from .pi_config import PiPerceptionConfig
from .moondream_client import MoondreamClient
from .tracker import ObjectTracker
from .scene_memory import SceneMemory
from .safety_monitor import SafetyMonitor
from .publisher import ScenePublisher
from .camera_pi import PiCameraClient

class PiPerceptionService:
    def __init__(self):
        self.config = PiPerceptionConfig()
        self.camera = PiCameraClient(resolution=(640, 480))
        self.moondream = MoondreamClient(self.config)
        self.tracker = ObjectTracker()
        self.memory = SceneMemory()
        self.safety = SafetyMonitor(self.config.safety_hand_confidence)
        self.publisher = ScenePublisher(output_path="/home/pi/xarm_scene_summary.json")

    def run_once(self):
        img_bytes = self.camera.capture_bytes()
        safety_state = self.safety.check(img_bytes)
        detections = self.moondream.detect(img_bytes, self.config.prompts)
        tracked = self.tracker.update(detections)
        self.memory.update_objects(tracked)
        summary = self.publisher.publish(tracked, safety_state)
        if self.safety.should_hold(safety_state):
            summary["emergency_hold"] = True
        return summary

    def run_loop(self, interval_s=2.0):
        import time
        try:
            while True:
                self.run_once()
                time.sleep(interval_s)
        finally:
            self.camera.stop()
