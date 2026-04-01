"""PIR motion sensor handler with mock fallback for development machines."""

import logging
import queue
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

_MOCK_TRIGGER_INTERVAL = 30  # seconds between mock triggers


class PIRSensor:
    """
    PIR sensor interface.

    Uses RPi.GPIO when available; falls back to a mock mode that fires
    automatically every _MOCK_TRIGGER_INTERVAL seconds for development testing.
    """

    def __init__(self, gpio_pin: int, cooldown_seconds: float, warmup_seconds: float):
        self._pin = gpio_pin
        self._cooldown = cooldown_seconds
        self._warmup = warmup_seconds
        self._mock = False
        self._GPIO = None
        self._trigger_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._last_trigger_time: float = 0.0
        self._mock_thread: Optional[threading.Thread] = None
        self._running = False

        # Try to import RPi.GPIO
        try:
            import RPi.GPIO as GPIO
            self._GPIO = GPIO
            logger.info("RPi.GPIO loaded — using hardware PIR on GPIO pin %d", gpio_pin)
        except (ImportError, RuntimeError):
            self._mock = True
            logger.warning(
                "RPi.GPIO not available — running in MOCK mode "
                "(auto-trigger every %ds)", _MOCK_TRIGGER_INTERVAL
            )

    def setup(self) -> None:
        """Arm the sensor. Waits warmup_seconds before returning."""
        if self._mock:
            logger.info("PIR mock mode: waiting %ds warmup", self._warmup)
            time.sleep(min(self._warmup, 2))  # cap mock warmup at 2s for convenience
            self._running = True
            self._start_mock_thread()
            return

        GPIO = self._GPIO
        GPIO.setmode(GPIO.BCM)
        GPIO.setup(self._pin, GPIO.IN)

        logger.info("Waiting %ds for PIR sensor to stabilise...", self._warmup)
        time.sleep(self._warmup)

        GPIO.add_event_detect(
            self._pin,
            GPIO.RISING,
            callback=self._gpio_callback,
            bouncetime=200,
        )
        self._running = True
        logger.info("PIR sensor armed on GPIO %d", self._pin)

    def _gpio_callback(self, channel: int) -> None:
        """Called by GPIO interrupt thread on RISING edge."""
        now = time.monotonic()
        if now - self._last_trigger_time < self._cooldown:
            logger.debug("PIR trigger ignored (within cooldown)")
            return
        self._last_trigger_time = now
        logger.debug("PIR triggered on GPIO %d", channel)
        self._trigger_queue.put(True)

    def _start_mock_thread(self) -> None:
        """Background thread that fires trigger events periodically in mock mode."""
        def _worker():
            logger.debug("Mock PIR thread started")
            while self._running:
                time.sleep(_MOCK_TRIGGER_INTERVAL)
                if not self._running:
                    break
                now = time.monotonic()
                if now - self._last_trigger_time >= self._cooldown:
                    logger.debug("Mock PIR auto-trigger fired")
                    self._last_trigger_time = now
                    self._trigger_queue.put(True)

        self._mock_thread = threading.Thread(target=_worker, daemon=True, name="pir-mock")
        self._mock_thread.start()

    def wait_for_trigger(self, timeout_seconds: Optional[float] = None) -> bool:
        """
        Block until PIR triggers or timeout.

        Returns True if triggered, False if timed out.
        Uses a SimpleQueue so triggers are never lost to a clear/wait race.
        """
        try:
            self._trigger_queue.get(timeout=timeout_seconds)
            logger.info("PIR motion detected")
            return True
        except queue.Empty:
            logger.debug("PIR wait timed out after %.1fs", timeout_seconds or 0)
            return False

    def cleanup(self) -> None:
        """Release GPIO resources."""
        self._running = False
        self._trigger_queue.put(None)  # unblock any waiting wait_for_trigger

        if self._mock_thread and self._mock_thread.is_alive():
            self._mock_thread.join(timeout=2)

        if self._GPIO is not None:
            try:
                self._GPIO.remove_event_detect(self._pin)
                self._GPIO.cleanup(self._pin)
            except Exception as exc:
                logger.debug("GPIO cleanup error: %s", exc)

        logger.info("PIR sensor cleaned up")
