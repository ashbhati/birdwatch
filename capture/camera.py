"""Camera abstraction: picamera2 on Pi, OpenCV VideoCapture on dev machines."""

import logging
import time
from typing import Optional

import numpy as np

logger = logging.getLogger(__name__)

_MOCK_COLORS = [
    (34, 139, 34),   # forest green
    (135, 206, 235), # sky blue
    (139, 69, 19),   # saddle brown
]


def _make_mock_frame(width: int, height: int, frame_index: int) -> np.ndarray:
    """Generate a synthetic BGR frame with a colour gradient and optional text overlay."""
    color = _MOCK_COLORS[frame_index % len(_MOCK_COLORS)]
    # BGR order for OpenCV
    frame = np.full((height, width, 3), color[::-1], dtype=np.uint8)

    # Add a simple pixel pattern (timestamp encoded as brightness variation)
    # so consecutive frames are visually distinct for pHash dedup testing
    stripe = (frame_index * 17) % 50
    if height > 100 and width > 100:
        frame[50:60, 50:50 + stripe + 5] = (200, 200, 200)

    try:
        import cv2
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        label = f"MOCK frame#{frame_index} {timestamp}"
        cv2.putText(
            frame, label,
            (30, 60),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.2,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
    except ImportError:
        pass  # cv2 not available; plain colour frame is fine for testing

    return frame


class Camera:
    """
    Camera abstraction.

    Priority order:
      1. picamera2  (Raspberry Pi)
      2. cv2.VideoCapture  (development machine with webcam)
      3. mock mode  (--mock flag or when neither is available)
    """

    def __init__(self, resolution: tuple, framerate: int, mock: bool = False):
        self._width, self._height = resolution
        self._framerate = framerate
        self._mock = mock
        self._backend: str = "none"
        self._cam = None
        self._picam = None
        self._frame_counter = 0

    def start(self) -> None:
        if self._mock:
            self._backend = "mock"
            logger.warning("Camera running in MOCK mode — synthetic frames will be generated")
            return

        # Try picamera2
        try:
            from picamera2 import Picamera2

            self._picam = Picamera2()
            cfg = self._picam.create_still_configuration(
                main={"size": (self._width, self._height), "format": "BGR888"}
            )
            self._picam.configure(cfg)
            self._picam.start()
            self._backend = "picamera2"
            logger.info("Camera started via picamera2 at %dx%d", self._width, self._height)
            return
        except Exception as exc:  # ImportError or hardware error
            self._picam = None  # ensure no half-constructed object leaks the camera device
            logger.warning("picamera2 unavailable (%s), falling back to OpenCV", exc)

        # Try OpenCV VideoCapture
        try:
            import cv2

            cap = cv2.VideoCapture(0)
            if not cap.isOpened():
                raise RuntimeError("cv2.VideoCapture(0) could not open")
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._height)
            cap.set(cv2.CAP_PROP_FPS, self._framerate)
            self._cam = cap
            self._backend = "opencv"
            logger.info(
                "Camera started via OpenCV VideoCapture at %dx%d", self._width, self._height
            )
            return
        except Exception as exc:
            logger.warning("OpenCV VideoCapture unavailable (%s), using mock mode", exc)

        self._backend = "mock"
        logger.warning("Camera running in MOCK mode — synthetic frames will be generated")

    def stop(self) -> None:
        if self._backend == "picamera2" and self._picam is not None:
            try:
                self._picam.stop()
                self._picam.close()
            except Exception as exc:
                logger.debug("Error stopping picamera2: %s", exc)
            self._picam = None

        if self._backend == "opencv" and self._cam is not None:
            try:
                self._cam.release()
            except Exception as exc:
                logger.debug("Error releasing OpenCV capture: %s", exc)
            self._cam = None

        logger.debug("Camera stopped (backend=%s)", self._backend)

    def _capture_one(self) -> np.ndarray:
        """Capture a single BGR frame."""
        if self._backend == "picamera2":
            frame = self._picam.capture_array()
            # picamera2 with BGR888 already returns BGR; shape=(H,W,3)
            return frame

        if self._backend == "opencv":
            import cv2

            ret, frame = self._cam.read()
            if not ret or frame is None:
                logger.warning("OpenCV frame read failed, returning blank frame")
                return np.zeros((self._height, self._width, 3), dtype=np.uint8)
            return frame

        # mock
        self._frame_counter += 1
        return _make_mock_frame(self._width, self._height, self._frame_counter)

    def capture_burst(self, n_frames: int, interval_ms: int) -> list[np.ndarray]:
        """Capture n_frames with interval_ms between captures. Returns list of BGR arrays."""
        frames = []
        interval_s = interval_ms / 1000.0
        for i in range(n_frames):
            frames.append(self._capture_one())
            if i < n_frames - 1:
                time.sleep(interval_s)
        logger.debug("Burst captured: %d frames (interval=%dms)", len(frames), interval_ms)
        return frames

    def __enter__(self) -> "Camera":
        self.start()
        return self

    def __exit__(self, *args) -> None:
        self.stop()
