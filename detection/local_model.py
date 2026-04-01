"""YOLOv8-nano animal detector."""

import logging
from dataclasses import dataclass, field

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class Detection:
    class_id: int
    confidence: float
    box: list  # [x1, y1, x2, y2]


@dataclass
class DetectionResult:
    has_animal: bool
    best_confidence: float
    detections: list = field(default_factory=list)


class AnimalDetector:
    def __init__(
        self,
        model_path: str,
        confidence_threshold: float,
        animal_classes: list,
    ):
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise ImportError(
                "ultralytics is required for local detection. "
                "Install it with: pip install ultralytics"
            ) from exc

        logger.info("Loading YOLO model from %s (auto-downloads if not present)", model_path)
        self._model = YOLO(model_path)
        self._conf_threshold = confidence_threshold
        self._animal_classes = set(animal_classes)
        logger.info(
            "AnimalDetector ready — conf=%.2f, classes=%s",
            confidence_threshold,
            sorted(animal_classes),
        )

    def detect(self, frame: np.ndarray) -> DetectionResult:
        """Run YOLO inference; return DetectionResult."""
        results = self._model(frame, verbose=False)[0]

        qualifying: list[Detection] = []
        for box in results.boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            if cls_id in self._animal_classes and conf >= self._conf_threshold:
                coords = box.xyxy[0].tolist()
                qualifying.append(Detection(class_id=cls_id, confidence=conf, box=coords))

        if not qualifying:
            return DetectionResult(has_animal=False, best_confidence=0.0, detections=[])

        best_conf = max(d.confidence for d in qualifying)
        return DetectionResult(has_animal=True, best_confidence=best_conf, detections=qualifying)

    def select_best_frame(
        self, frames: list[np.ndarray]
    ) -> tuple[np.ndarray, DetectionResult]:
        """
        Given a burst of frames, return the one with highest animal confidence.
        If no frame has animals, return (frames[0], result with has_animal=False).
        """
        if not frames:
            raise ValueError("frames list is empty")

        best_frame = frames[0]
        best_result = DetectionResult(has_animal=False, best_confidence=0.0)

        for frame in frames:
            result = self.detect(frame)
            if result.has_animal and result.best_confidence > best_result.best_confidence:
                best_frame = frame
                best_result = result

        if best_result.has_animal:
            logger.debug(
                "Best frame selected: confidence=%.2f, detections=%d",
                best_result.best_confidence,
                len(best_result.detections),
            )
        else:
            logger.debug("No animal detected in any of %d frames", len(frames))

        return best_frame, best_result
