"""Raspberry Pi 5 optimized config for perception service."""
from .config import PerceptionConfig

class PiPerceptionConfig(PerceptionConfig):
    def __init__(self):
        super().__init__()
        # Lower resolution for Pi camera to keep FPS up
        self.camera_index = -1  # Use picamera2
        self.detection_interval_s = 2.0  # slower on Pi CPU
        self.prompts = ["pen", "phone", "mug", "envelope", "trash", "coffee cup"]
        # Moondream2 is heavy; use quantized or fallback to local CLIP-based detector
        self.moondream_model_path = "Moondream2-INT4"
        self.track_iou_threshold = 0.35
        self.safety_hand_confidence = 0.5

    @property
    def backend(self):
        return "picamera2"
