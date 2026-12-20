"""Mac camera capture (OpenCV / AVFoundation). The camera is opened per
capture, so its light is only on while a picture is being taken."""
from __future__ import annotations

import sys
import time


class CameraError(RuntimeError):
    pass


_PERMISSION_HINT = (
    "On macOS, the app that launched this program (Terminal, iTerm, VS Code, Claude) needs "
    "Camera access: System Settings > Privacy & Security > Camera. If it isn't listed, run "
    "`xarm-agent cameras` from Terminal once so macOS shows the permission prompt."
)


def _cv2():
    try:
        import cv2
    except ImportError as exc:
        raise CameraError("opencv is missing. Run: pip install opencv-python-headless") from exc
    return cv2


def _open(index: int):
    cv2 = _cv2()
    backend = cv2.CAP_AVFOUNDATION if sys.platform == "darwin" else cv2.CAP_ANY
    cap = cv2.VideoCapture(index, backend)
    if not cap.isOpened():
        cap.release()
        raise CameraError(f"Could not open camera {index}. {_PERMISSION_HINT}")
    return cap


def grab_frame(index: int = 0, warmup: int = 12, timeout_s: float = 6.0):
    """Return one BGR frame. The first frames after opening are dark while
    auto-exposure settles, so a few are discarded."""
    cap = _open(index)
    try:
        frame, good = None, 0
        start = time.monotonic()
        while time.monotonic() - start < timeout_s:
            ok, f = cap.read()
            if ok and f is not None:
                frame, good = f, good + 1
                if good >= warmup and float(f.mean()) > 3:
                    break
        if frame is None:
            raise CameraError(f"Camera {index} opened but returned no frames. {_PERMISSION_HINT}")
        return frame
    finally:
        cap.release()


def encode_jpeg(frame, max_width: int = 1024, quality: int = 80) -> bytes:
    cv2 = _cv2()
    h, w = frame.shape[:2]
    if w > max_width:
        frame = cv2.resize(frame, (max_width, round(h * max_width / w)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise CameraError("JPEG encoding failed.")
    return buf.tobytes()


def capture_jpeg(index: int = 0, max_width: int = 1024, quality: int = 80) -> bytes:
    return encode_jpeg(grab_frame(index), max_width=max_width, quality=quality)


def probe_cameras(max_index: int = 4) -> list[dict]:
    """Try camera indexes 0..max_index. Returns one dict per index with
    ok / width / height / brightness and the JPEG bytes when a frame was read."""
    found = []
    for index in range(max_index + 1):
        try:
            frame = grab_frame(index, warmup=6, timeout_s=4.0)
        except CameraError as exc:
            found.append({"index": index, "ok": False, "error": str(exc)})
            continue
        h, w = frame.shape[:2]
        found.append({
            "index": index, "ok": True, "width": w, "height": h,
            "brightness": round(float(frame.mean()), 1),
            "jpeg": encode_jpeg(frame, max_width=640),
        })
    return found
