"""APScheduler-based notification scheduler for daily summaries."""

import logging
import sqlite3
from datetime import date
from typing import Callable, Optional

logger = logging.getLogger(__name__)


class NotificationScheduler:
    """
    Schedules a daily summary notification at a configured hour.

    Uses APScheduler BackgroundScheduler so it runs in a daemon thread
    alongside the capture pipeline.
    """

    def __init__(
        self,
        config: dict,
        db_conn_factory: Callable[[], sqlite3.Connection],
        pushover_client,
    ):
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
            from apscheduler.triggers.cron import CronTrigger
        except ImportError as exc:
            raise ImportError(
                "apscheduler is required. Install with: pip install apscheduler"
            ) from exc

        self._db_conn_factory = db_conn_factory
        self._pushover = pushover_client
        self._config = config

        notif_cfg = config.get("notifications", {})
        summary_hour = int(notif_cfg.get("summary_hour", 20))
        tz = config.get("location", {}).get("timezone", "America/New_York")

        self._scheduler = BackgroundScheduler(timezone=tz)
        self._scheduler.add_job(
            self._send_daily_summary,
            CronTrigger(hour=summary_hour, minute=0, timezone=tz),
            id="daily_summary",
            replace_existing=True,
            misfire_grace_time=3600,  # allow up to 1h late execution
        )
        logger.info(
            "NotificationScheduler configured: daily summary at %02d:00 %s", summary_hour, tz
        )

    def start(self) -> None:
        """Start the background scheduler."""
        self._scheduler.start()
        logger.info("NotificationScheduler started")

    def stop(self) -> None:
        """Shut down the scheduler gracefully."""
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            logger.info("NotificationScheduler stopped")

    def _send_daily_summary(self) -> None:
        """Job callback: retrieve today's stats and send Pushover notification."""
        from storage import database as db

        today_str = date.today().isoformat()
        logger.info("Running daily summary job for %s", today_str)

        conn = None
        try:
            conn = self._db_conn_factory()

            # Ensure daily summary is up to date
            db.upsert_daily_summary(conn, today_str)

            summary = db.get_unsent_summary(conn, today_str)
            if summary is None:
                logger.info("Daily summary for %s already sent or empty — skipping", today_str)
                return

            # Augment with most frequent species of the day
            day_start = f"{today_str}T00:00:00"
            day_end = f"{today_str}T23:59:59.999999"
            row = conn.execute(
                """
                SELECT common_name, COUNT(*) as cnt
                FROM visits
                WHERE timestamp BETWEEN ? AND ?
                  AND is_squirrel = 0
                  AND common_name != 'Unknown'
                GROUP BY common_name
                ORDER BY cnt DESC
                LIMIT 1
                """,
                (day_start, day_end),
            ).fetchone()
            if row:
                summary["most_frequent_species"] = row["common_name"]

            if self._pushover is None:
                logger.info("Pushover not configured — skipping notification send")
                return

            success = self._pushover.send_daily_summary(summary)
            if success:
                db.mark_summary_sent(conn, today_str)
            else:
                logger.warning("Pushover send failed — will retry at next run")

        except Exception as exc:
            logger.error("Daily summary job failed: %s", exc)
        finally:
            # Only close if we created this connection ourselves
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
