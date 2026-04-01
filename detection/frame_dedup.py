"""Perceptual hash deduplication to avoid saving near-identical frames."""

import logging

import numpy as np

logger = logging.getLogger(__name__)


class FrameDeduplicator:
    def __init__(self, hamming_threshold: int = 10):
        try:
            import imagehash
            from PIL import Image
            self._imagehash = imagehash
            self._Image = Image
        except ImportError as exc:
            raise ImportError(
                "imagehash and Pillow are required. "
                "Install with: pip install imagehash Pillow"
            ) from exc

        self._last_hash = None
        self._threshold = hamming_threshold
        logger.debug("FrameDeduplicator initialised (hamming_threshold=%d)", hamming_threshold)

    def _frame_to_pil(self, frame: np.ndarray):
        """Convert BGR numpy array to PIL RGB image."""
        if frame.ndim == 3 and frame.shape[2] == 3:
            rgb = frame[:, :, ::-1]
        else:
            rgb = frame
        return self._Image.fromarray(rgb.astype("uint8"))

    def is_novel(self, frame: np.ndarray) -> bool:
        """
        Return True if this frame is sufficiently different from the last seen frame.
        Updates internal state when a novel frame is accepted.
        """
        pil = self._frame_to_pil(frame)
        current_hash = self._imagehash.phash(pil)

        if self._last_hash is None:
            self._last_hash = current_hash
            logger.debug("No previous hash — accepting first frame")
            return True

        distance = current_hash - self._last_hash
        logger.debug("pHash hamming distance: %d (threshold=%d)", distance, self._threshold)

        if distance > self._threshold:
            self._last_hash = current_hash
            return True

        logger.debug("Frame too similar (distance=%d) — skipping", distance)
        return False

    def reset(self) -> None:
        """Clear stored hash, e.g. at start of a new day."""
        self._last_hash = None
        logger.debug("FrameDeduplicator reset")
