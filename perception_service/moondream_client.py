"""Moondream2 promptable detection client.

Moondream2 provides local VLM capabilities for object detection via natural language prompts.
This stub implements the interface; replace with actual Moondream2 loading code.
"""
from typing import List, Dict, Any
from .config import PerceptionConfig

class MoondreamClient:
    def __init__(self, config: PerceptionConfig):
        self.config = config
        self.model = None
        # TODO: load Moondream2 model here
        # from moondream import Moondream
        # self.model = Moondream.from_pretrained(config.moondream_model_path)

    def detect(self, image_bytes: bytes, prompts: List[str] = None) -> List[Dict[str, Any]]:
        """
        Run promptable detection on image bytes.
        Returns list of detections with class, bbox_px, caption, confidence.
        """
        prompts = prompts or self.config.prompts
        # TODO: actual inference
        # results = []
        # for prompt in prompts:
        #     out = self.model.query(image_bytes, f"Find {prompt} and give bbox")
        #     results.append(parse_output(out))
        # return results

        # Stub return
        return [
            {
                "class": p,
                "bbox_px": [0, 0, 100, 100],
                "caption": f"stub detection for {p}",
                "confidence": 0.0
            }
            for p in prompts
        ]

    def is_available(self) -> bool:
        return self.model is not None
