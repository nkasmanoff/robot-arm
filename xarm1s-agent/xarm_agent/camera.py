"""Camera capture. Two backends:

- opencv: OpenCV VideoCapture (AVFoundation on macOS, V4L2 on Linux). Mac cameras and
  USB webcams.
- picamera2: the Raspberry Pi camera module (CSI ribbon cable) through libcamera, which
  plain OpenCV cannot open on a Pi 5. Install with `sudo apt install python3-picamera2`;
  the venv must be created with --system-site-packages to see it.

"auto" (the default) picks picamera2 on Linux when it finds a Pi camera module, and
opencv otherwise. The camera is opened per capture, so it is only on while a picture is
being taken.
"""
from __future__ import annotations

import sys
import time

BACKENDS = ("auto", "opencv", "picamera2")


class CameraError(RuntimeError):
    pass


if sys.platform == "darwin":
    _PERMISSION_HINT = (
        "On macOS, the app that launched this program (Terminal, iTerm, VS Code, Claude) needs "
        "Camera access: System Settings > Privacy & Security > Camera. If it isn't listed, run "
        "`xarm-agent cameras` from Terminal once so macOS shows the permission prompt."
    )
else:
    _PERMISSION_HINT = (
        "Check the camera is connected and not in use by another program. On Linux your user "
        "needs access to /dev/video* (the 'video' group). For a Raspberry Pi camera module, "
        "use the picamera2 backend: xarm-agent set-camera N --backend picamera2"
    )

_PICAMERA2_HINT = (
    "Install it with `sudo apt install python3-picamera2`, then recreate the venv with "
    "--system-site-packages so it can see it (./setup.sh does this on a Pi)."
)


def _cv2():
    try:
        import cv2
    except ImportError as exc:
        raise CameraError("opencv is missing. Run: pip install opencv-python-headless") from exc
    return cv2


def _picamera2_class():
    """The Picamera2 class, or None when picamera2 is not installed."""
    try:
        from picamera2 import Picamera2
    except Exception:      # ImportError, or libcamera failing to load
        return None
    return Picamera2


def _pi_cameras() -> list[dict]:
    """libcamera's camera list. Empty if picamera2 is missing or finds nothing."""
    cls = _picamera2_class()
    if cls is None:
        return []
    try:
        return list(cls.global_camera_info())
    except Exception:
        return []


def resolve_backend(backend: str = "auto") -> str:
    if backend not in BACKENDS:
        raise CameraError(f"Unknown camera backend {backend!r}; use one of {', '.join(BACKENDS)}.")
    if backend != "auto":
        return backend
    if sys.platform.startswith("linux"):
        # libcamera also lists USB webcams; only a camera module means picamera2 is needed.
        if any("usb" not in str(c.get("Id", "")).lower() for c in _pi_cameras()):
            return "picamera2"
    return "opencv"


# --- opencv -----------------------------------------------------------------
def _open_opencv(index: int):
    cv2 = _cv2()
    backend = cv2.CAP_AVFOUNDATION if sys.platform == "darwin" else cv2.CAP_ANY
    cap = cv2.VideoCapture(index, backend)
    if not cap.isOpened():
        cap.release()
        raise CameraError(f"Could not open camera {index}. {_PERMISSION_HINT}")
    return cap


def _settle(read, index: int, warmup: int, timeout_s: float):
    """Read frames until auto-exposure has settled. The first frames after opening are
    dark, so `warmup` good frames are read before one is returned."""
    frame, good = None, 0
    start = time.monotonic()
    while time.monotonic() - start < timeout_s:
        f = read()
        if f is not None:
            frame, good = f, good + 1
            if good >= warmup and float(f.mean()) > 3:
                break
    if frame is None:
        raise CameraError(f"Camera {index} opened but returned no frames. {_PERMISSION_HINT}")
    return frame


def _grab_opencv(index: int, warmup: int, timeout_s: float):
    cap = _open_opencv(index)

    def read():
        ok, f = cap.read()
        return f if ok else None

    try:
        return _settle(read, index, warmup, timeout_s)
    finally:
        cap.release()


# --- picamera2 --------------------------------------------------------------
def _grab_picamera2(index: int, warmup: int, timeout_s: float, size=(1280, 720)):
    cls = _picamera2_class()
    if cls is None:
        raise CameraError(f"picamera2 is not available. {_PICAMERA2_HINT}")
    try:
        cam = cls(camera_num=index)
    except Exception as exc:
        raise CameraError(f"Could not open Pi camera {index} ({exc or type(exc).__name__}). "
                          "Check the ribbon cable and that no other program (rpicam-*) is using it.") from exc
    try:
        # picamera2's "RGB888" is stored B, G, R: the same order OpenCV uses.
        cam.configure(cam.create_video_configuration(main={"format": "RGB888", "size": size}))
        cam.start()

        def read():
            f = cam.capture_array("main")
            return f[:, :, :3] if f is not None else None

        return _settle(read, index, warmup, timeout_s)
    except CameraError:
        raise
    except Exception as exc:
        raise CameraError(f"Pi camera {index} failed: {exc or type(exc).__name__}") from exc
    finally:
        for step in (cam.stop, cam.close):
            try:
                step()
            except Exception:
                pass


# --- public -----------------------------------------------------------------
def grab_frame(index: int = 0, warmup: int = 12, timeout_s: float = 6.0, backend: str = "auto"):
    """Return one BGR frame (numpy array, height x width x 3)."""
    if resolve_backend(backend) == "picamera2":
        return _grab_picamera2(index, warmup, timeout_s)
    return _grab_opencv(index, warmup, timeout_s)


def encode_jpeg(frame, max_width: int = 1024, quality: int = 80) -> bytes:
    cv2 = _cv2()
    h, w = frame.shape[:2]
    if w > max_width:
        frame = cv2.resize(frame, (max_width, round(h * max_width / w)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise CameraError("JPEG encoding failed.")
    return buf.tobytes()


def capture_jpeg(index: int = 0, max_width: int = 1024, quality: int = 80, backend: str = "auto") -> bytes:
    return encode_jpeg(grab_frame(index, backend=backend), max_width=max_width, quality=quality)


def probe_cameras(max_index: int = 4, backend: str = "auto") -> list[dict]:
    """Try camera indexes 0..max_index with the chosen backend. Returns one dict per index
    with ok / width / height / brightness and the JPEG bytes when a frame was read."""
    chosen = resolve_backend(backend)
    if chosen == "picamera2":
        max_index = min(max_index, len(_pi_cameras()) - 1)
    found = []
    for index in range(max_index + 1):
        try:
            frame = grab_frame(index, warmup=6, timeout_s=4.0, backend=chosen)
        except CameraError as exc:
            found.append({"index": index, "backend": chosen, "ok": False, "error": str(exc)})
            continue
        h, w = frame.shape[:2]
        found.append({
            "index": index, "backend": chosen, "ok": True, "width": w, "height": h,
            "brightness": round(float(frame.mean()), 1),
            "jpeg": encode_jpeg(frame, max_width=640),
        })
    return found
