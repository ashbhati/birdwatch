"""Pushover notification client (uses only urllib.request — no extra deps)."""

import json
import logging
import urllib.parse
import urllib.request
from datetime import date
from typing import Optional

logger = logging.getLogger(__name__)

PUSHOVER_API_URL = "https://api.pushover.net/1/messages.json"


class PushoverClient:
    """Send notifications via Pushover."""

    def __init__(self, app_token: str, user_key: str):
        self._app_token = app_token
        self._user_key = user_key
        logger.info("PushoverClient initialised")

    def send(self, title: str, message: str, priority: int = 0) -> bool:
        """
        POST a message to Pushover.

        priority: -2=lowest, -1=low, 0=normal, 1=high, 2=emergency
        Returns True on success, False on failure (logs error, never raises).
        """
        payload = {
            "token": self._app_token,
            "user": self._user_key,
            "title": title,
            "message": message,
            "priority": priority,
        }
        data = urllib.parse.urlencode(payload).encode("utf-8")

        try:
            req = urllib.request.Request(
                PUSHOVER_API_URL,
                data=data,
                method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read().decode("utf-8")
                result = json.loads(body)
                if result.get("status") == 1:
                    logger.info("Pushover notification sent: %r", title)
                    return True
                else:
                    logger.error("Pushover API error: %s", result)
                    return False
        except Exception as exc:
            logger.error("Failed to send Pushover notification: %s", exc)
            return False

    def send_daily_summary(self, summary: dict) -> bool:
        """
        Format and send a daily BirdWatch summary notification.

        summary dict keys: date, total_visits, unique_species, squirrel_visits,
                           rare_species (list of str), hero_photo_path
        """
        summary_date = summary.get("date") or date.today().isoformat()
        total = summary.get("total_visits", 0)
        unique = summary.get("unique_species", 0)
        squirrels = summary.get("squirrel_visits", 0)
        rare = summary.get("rare_species") or []

        # Find most frequent species from visits if available
        most_frequent = summary.get("most_frequent_species", "")

        lines = [
            f"BirdWatch Daily Summary — {summary_date}",
            "",
            f"Birds today: {total} visit{'s' if total != 1 else ''}, {unique} species",
        ]

        if most_frequent:
            lines.append(f"Most frequent: {most_frequent}")

        lines.append(f"Squirrel alerts: {squirrels}")

        if rare:
            rare_str = ", ".join(rare)
            lines.append(f"Rare visitors: {rare_str}")

        message = "\n".join(lines)
        title = f"BirdWatch: {total} visits, {unique} species"

        return self.send(title=title, message=message, priority=0)
