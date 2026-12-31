from dataclasses import dataclass
from typing import List

@dataclass
class PerceptionConfig:
    camera_index: int = 0
    moondream_model_path: str = "Moondream2"
    prompts: List[str] = None
    detection_interval_s: float = 1.0
    track_iou_threshold: float = 0.3
    safety_hand_confidence: float = 0.6

    def __post_init__(self):
        if self.prompts is None:
            self.prompts = ["pen", "phone", "mug", "envelope", "trash", "coffee cup", "paper"]
