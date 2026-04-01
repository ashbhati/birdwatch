"""Main capture pipeline — orchestrates PIR → Camera → YOLO → dedup → Claude → DB."""

import json
import logging
import time
import zoneinfo
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from storage import database as db

logger = logging.getLogger(__name__)


def _get_sun_times(lat: float, lon: float, tz_name: str, for_date: date):
    """Return (sunrise, sunset) as timezone-aware datetime objects."""
    from astral import LocationInfo
    from astral.sun import sun
    import zoneinfo

    loc = LocationInfo(
        name="BirdWatch",
        region="",
        timezone=tz_name,
        latitude=lat,
        longitude=lon,
    )
    s = sun(loc.observer, date=for_date, tzinfo=zoneinfo.ZoneInfo(tz_name))
    return s["sunrise"], s["sunset"]


class CapturePipeline:
    """
    Top-level orchestrator for the BirdWatch capture loop.

    Constructor args:
        config                : parsed config.yaml dict
        db_conn               : sqlite3 connection (persistent)
        detector              : AnimalDetector instance
        deduplicator          : FrameDeduplicator instance
        claude_client         : ClaudeVisionClient instance
        photo_manager_fn      : callable(photos_dir, frame, timestamp, slug) → rel_path
        notification_scheduler: NotificationScheduler instance (already started)
    """

    def __init__(
        self,
        config: dict,
        db_conn,
        detector,
        deduplicator,
        claude_client,
        photo_manager_fn: Callable,
        notification_scheduler,
        mock: bool = False,
    ):
        self._config = config
        self._db = db_conn
        self._detector = detector
        self._dedup = deduplicator
        self._claude = claude_client
        self._save_photo = photo_manager_fn
        self._scheduler = notification_scheduler
        self._mock = mock

        loc = config["location"]
        self._lat = loc["latitude"]
        self._lon = loc["longitude"]
        self._tz = loc["timezone"]

        self._photos_dir = config["storage"]["photos_dir"]
        self._rare_threshold = config["rare_bird"]["threshold_visits_30_days"]
        self._shutdown = False

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Main loop. Runs until shutdown() is called."""
        logger.info("CapturePipeline starting (mock=%s)", self._mock)

        from capture.camera import Camera
        from capture.pir import PIRSensor

        cam_cfg = self._config["camera"]
        pir_cfg = self._config["pir"]

        while not self._shutdown:
            today = date.today()
            try:
                sunrise, sunset = _get_sun_times(self._lat, self._lon, self._tz, today)
            except Exception as exc:
                logger.error("Failed to calculate sun times: %s — retrying in 60s", exc)
                time.sleep(60)
                continue

            now = datetime.now(sunrise.tzinfo)
            logger.info(
                "Sun times for %s: sunrise=%s sunset=%s (now=%s)",
                today, sunrise.strftime("%H:%M"), sunset.strftime("%H:%M"), now.strftime("%H:%M"),
            )

            if now < sunrise:
                wait = (sunrise - now).total_seconds()
                logger.info("Before sunrise — sleeping %.0fs until %s", wait, sunrise.strftime("%H:%M"))
                self._interruptible_sleep(wait)
                self._dedup.reset()  # discard last frame hash from previous day
                continue

            if now >= sunset:
                # Sleep until tomorrow's sunrise
                tomorrow = today + timedelta(days=1)
                try:
                    t_sunrise, _ = _get_sun_times(self._lat, self._lon, self._tz, tomorrow)
                except Exception:
                    t_sunrise = sunrise + timedelta(hours=24)
                wait = (t_sunrise - now).total_seconds()
                logger.info("After sunset — sleeping %.0fs until tomorrow's sunrise", wait)
                self._interruptible_sleep(wait)
                self._dedup.reset()
                continue

            # Daytime loop
            logger.info("Daytime active — arming camera and PIR sensor")
            self._dedup.reset()  # fresh session; discard any stale hash from previous day
            pir = PIRSensor(
                gpio_pin=pir_cfg["gpio_pin"],
                cooldown_seconds=pir_cfg["cooldown_seconds"],
                warmup_seconds=0 if self._mock else pir_cfg["warmup_seconds"],
            )
            pir.setup()

            try:
                with Camera(
                    resolution=tuple(cam_cfg["resolution"]),
                    framerate=cam_cfg["framerate"],
                    mock=self._mock,
                ) as cam:
                    self._daytime_loop(cam, pir, sunset)
            finally:
                pir.cleanup()  # always release GPIO even if Camera.__exit__ raises

            logger.info("Daytime loop ended for %s", today)
            # outer loop will recalculate sun times and sleep to tomorrow

    def shutdown(self) -> None:
        """Signal the pipeline to stop gracefully."""
        self._shutdown = True
        logger.info("CapturePipeline shutdown requested")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _daytime_loop(self, cam, pir, sunset) -> None:
        """Inner loop: wait for PIR, capture, process, repeat until sunset."""
        cam_cfg = self._config["camera"]

        while not self._shutdown:
            now = datetime.now(sunset.tzinfo)
            secs_left = (sunset - now).total_seconds()
            if secs_left <= 0:
                logger.info("Sunset reached — ending daytime loop")
                break

            logger.debug("Waiting for PIR trigger (timeout=%.0fs)", secs_left)
            triggered = pir.wait_for_trigger(timeout_seconds=min(secs_left, 300))

            if not triggered:
                # Timeout — re-check sunset
                continue

            logger.info("PIR triggered — capturing burst")
            frames = cam.capture_burst(
                n_frames=cam_cfg["burst_frames"],
                interval_ms=cam_cfg["burst_interval_ms"],
            )

            best_frame, detection = self._detector.select_best_frame(frames)

            if not detection.has_animal:
                logger.info("YOLO: no animal detected in burst — ignoring")
                continue

            logger.info(
                "YOLO: animal detected (confidence=%.2f, detections=%d)",
                detection.best_confidence, len(detection.detections),
            )

            if not self._dedup.is_novel(best_frame):
                logger.info("Frame deduplicated — too similar to previous, skipping")
                continue

            self._process_detection(best_frame)

    def _process_detection(self, frame) -> None:
        """Send frame to Claude, save photo, update DB."""
        # Use timezone-aware timestamp so visits land in the correct local day
        tz = zoneinfo.ZoneInfo(self._tz)
        timestamp = datetime.now(tz=tz)
        today_str = timestamp.date().isoformat()

        # Claude vision identification
        try:
            result = self._claude.identify(frame)
        except Exception as exc:
            logger.error("Claude API error: %s — using Unknown species", exc)
            result = {
                "species": "Unknown",
                "common_name": "Unknown",
                "confidence": 0.0,
                "is_bird": True,
                "is_squirrel": False,
                "count": 1,
                "description": "Identification failed",
            }

        species = result.get("species") or "Unknown"
        common_name = result.get("common_name") or "Unknown"
        confidence = float(result.get("confidence") or 0.0)
        is_bird = int(bool(result.get("is_bird", True)))
        is_squirrel = int(bool(result.get("is_squirrel", False)))
        count = int(result.get("count") if result.get("count") is not None else 1)
        description = result.get("description") or ""

        # Determine rarity — query visits table directly to avoid stale cached counts
        is_rare = 0
        if species != "Unknown" and not is_squirrel:
            cutoff = (datetime.now(tz=zoneinfo.ZoneInfo(self._tz)) - timedelta(days=30)).isoformat()
            row = self._db.execute(
                "SELECT COUNT(*) FROM visits WHERE species = ? AND timestamp >= ?",
                (species, cutoff),
            ).fetchone()
            visits_30 = row[0] if row else 0
            if visits_30 < self._rare_threshold:
                is_rare = 1
                logger.info("Rare visitor detected: %s (%s)", common_name, species)

        # Build species slug for filename
        slug = common_name.lower().replace(" ", "_") if common_name != "Unknown" else "unknown"

        # Save photo
        try:
            photo_path = self._save_photo(self._photos_dir, frame, timestamp, slug)
        except Exception as exc:
            logger.error("Failed to save photo: %s", exc)
            photo_path = None

        visit = {
            "timestamp": timestamp.isoformat(),
            "species": species,
            "common_name": common_name,
            "confidence": confidence,
            "is_squirrel": is_squirrel,
            "is_bird": is_bird,
            "is_rare": is_rare,
            "count": count,
            "description": description,
            "photo_path": photo_path,
            "claude_raw": json.dumps(result),
        }

        try:
            visit_id = db.insert_visit(self._db, visit)
            logger.info(
                "Visit recorded: id=%d species=%s rare=%d", visit_id, common_name, is_rare
            )
        except Exception as exc:
            logger.error("DB insert_visit failed: %s", exc)
            return

        # Update species stats — skip for squirrels (tracked separately in daily_summary)
        if not is_squirrel:
            try:
                db.update_species_stats(
                    self._db, species, common_name,
                    is_rare=bool(is_rare), photo_path=photo_path,
                )
            except Exception as exc:
                logger.error("DB update_species_stats failed: %s", exc)

        # Upsert daily summary
        try:
            db.upsert_daily_summary(self._db, today_str)
        except Exception as exc:
            logger.error("DB upsert_daily_summary failed: %s", exc)

        # Set daily hero photo if rare and none yet
        if is_rare and photo_path:
            try:
                db.set_daily_hero_photo(self._db, today_str, photo_path)
                logger.info("Set hero photo for %s: %s", today_str, photo_path)
            except Exception as exc:
                logger.error("Failed to set hero photo: %s", exc)

        # Warn if SD card usage is high
        try:
            from storage.photo_manager import get_storage_usage_gb
            usage = get_storage_usage_gb(self._photos_dir)
            max_gb = self._config["storage"].get("max_sd_usage_gb", 20.0)
            if usage > max_gb:
                logger.warning(
                    "Photo storage %.1f GB exceeds max %.1f GB!", usage, max_gb
                )
        except Exception:
            pass

    def _interruptible_sleep(self, seconds: float) -> None:
        """Sleep in short chunks so we can respond to shutdown quickly."""
        chunk = 5.0
        elapsed = 0.0
        while elapsed < seconds and not self._shutdown:
            sleep_for = min(chunk, seconds - elapsed)
            time.sleep(sleep_for)
            elapsed += sleep_for

    # ------------------------------------------------------------------
    # Sun time helpers (exposed for testing / external use)
    # ------------------------------------------------------------------

    def _is_daytime(self) -> bool:
        today = date.today()
        try:
            sunrise, sunset = _get_sun_times(self._lat, self._lon, self._tz, today)
            now = datetime.now(sunrise.tzinfo)
            return sunrise <= now < sunset
        except Exception:
            return False  # safe default: don't run camera if sun times unavailable

    def _seconds_until_sunrise(self) -> float:
        today = date.today()
        sunrise, _ = _get_sun_times(self._lat, self._lon, self._tz, today)
        now = datetime.now(sunrise.tzinfo)
        return max(0.0, (sunrise - now).total_seconds())

    def _seconds_until_sunset(self) -> float:
        today = date.today()
        _, sunset = _get_sun_times(self._lat, self._lon, self._tz, today)
        now = datetime.now(sunset.tzinfo)
        return max(0.0, (sunset - now).total_seconds())
