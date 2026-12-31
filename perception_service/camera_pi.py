"""Picamera2 camera client for Raspberry Pi."""
try:
    from picamera2 import Picamera2
    PICAMERA_AVAILABLE = True
except Exception:
    PICAMERA_AVAILABLE = False

class PiCameraClient:
    def __init__(self, resolution=(640, 480)):
        if not PICAMERA_AVAILABLE:
            raise RuntimeError("picamera2 not available")
        self.picam2 = Picamera2()
        config = self.picam2.create_preview_configuration(main={"size": resolution})
        self.picam2.configure()
        self.picam2.start()

    def capture_bytes(self) -> bytes:
        from io import BytesIO
        from PIL import Image
        frame = self.picam2.capture_array()
        img = Image.fromarray(frame)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return buf.getvalue()

    def stop(self):
        self.picam2.stop()
