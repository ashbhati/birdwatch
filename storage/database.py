"""SQLite storage layer for BirdWatch."""

import json
import logging
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS visits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    species TEXT,
    common_name TEXT,
    confidence REAL,
    is_squirrel INTEGER DEFAULT 0,
    is_bird INTEGER DEFAULT 1,
    is_rare INTEGER DEFAULT 0,
    count INTEGER DEFAULT 1,
    description TEXT,
    photo_path TEXT,
    claude_raw TEXT
);

CREATE INDEX IF NOT EXISTS idx_visits_timestamp ON visits(timestamp);
CREATE INDEX IF NOT EXISTS idx_visits_species ON visits(species);

CREATE TABLE IF NOT EXISTS species_stats (
    species TEXT PRIMARY KEY,
    common_name TEXT,
    total_visits INTEGER DEFAULT 0,
    visits_last_30_days INTEGER DEFAULT 0,
    first_seen TEXT,
    last_seen TEXT,
    hero_photo_path TEXT
);

CREATE TABLE IF NOT EXISTS daily_summary (
    date TEXT PRIMARY KEY,
    total_visits INTEGER DEFAULT 0,
    unique_species INTEGER DEFAULT 0,
    squirrel_visits INTEGER DEFAULT 0,
    rare_species TEXT DEFAULT '[]',
    hero_photo_path TEXT,
    summary_sent INTEGER DEFAULT 0
);
"""


def init_db(db_path: str) -> sqlite3.Connection:
    """Create tables, set WAL mode, return a persistent connection."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row

    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(SCHEMA)
    conn.commit()

    logger.info("Database initialised at %s (WAL mode)", db_path)
    return conn


def insert_visit(conn: sqlite3.Connection, visit_dict: dict) -> int:
    """Insert a visit record, return new id."""
    sql = """
        INSERT INTO visits
            (timestamp, species, common_name, confidence, is_squirrel, is_bird,
             is_rare, count, description, photo_path, claude_raw)
        VALUES
            (:timestamp, :species, :common_name, :confidence, :is_squirrel, :is_bird,
             :is_rare, :count, :description, :photo_path, :claude_raw)
    """
    defaults = {
        "timestamp": datetime.now().isoformat(),
        "species": "Unknown",
        "common_name": "Unknown",
        "confidence": 0.0,
        "is_squirrel": 0,
        "is_bird": 1,
        "is_rare": 0,
        "count": 1,
        "description": "",
        "photo_path": None,
        "claude_raw": None,
    }
    record = {**defaults, **visit_dict}
    cursor = conn.execute(sql, record)
    conn.commit()
    logger.debug("Inserted visit id=%d species=%s", cursor.lastrowid, record["species"])
    return cursor.lastrowid


def update_species_stats(
    conn: sqlite3.Connection,
    species: str,
    common_name: str,
    is_rare: bool = False,
    photo_path: str = None,
) -> None:
    """Upsert species_stats, recalculating visits_last_30_days from the visits table."""
    cutoff = (datetime.now() - timedelta(days=30)).isoformat()

    row = conn.execute(
        "SELECT total_visits, first_seen, hero_photo_path FROM species_stats WHERE species = ?",
        (species,),
    ).fetchone()

    # Count all visits for this species
    total = conn.execute(
        "SELECT COUNT(*) FROM visits WHERE species = ?", (species,)
    ).fetchone()[0]

    last_30 = conn.execute(
        "SELECT COUNT(*) FROM visits WHERE species = ? AND timestamp >= ?",
        (species, cutoff),
    ).fetchone()[0]

    now_iso = datetime.now().isoformat()

    if row is None:
        first_seen = now_iso
        hero = photo_path
        conn.execute(
            """
            INSERT INTO species_stats
                (species, common_name, total_visits, visits_last_30_days,
                 first_seen, last_seen, hero_photo_path)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (species, common_name, total, last_30, first_seen, now_iso, hero),
        )
    else:
        first_seen = row["first_seen"]
        # Keep existing hero unless we have a better (rare) photo or no hero yet
        hero = row["hero_photo_path"]
        if photo_path and (hero is None or is_rare):
            hero = photo_path
        conn.execute(
            """
            UPDATE species_stats
            SET common_name = ?,
                total_visits = ?,
                visits_last_30_days = ?,
                last_seen = ?,
                hero_photo_path = COALESCE(?, hero_photo_path)
            WHERE species = ?
            """,
            (common_name, total, last_30, now_iso, hero, species),
        )

    conn.commit()
    logger.debug("Updated species_stats for %s (total=%d, last30=%d)", species, total, last_30)


def upsert_daily_summary(conn: sqlite3.Connection, date_str: str) -> None:
    """Recalculate and upsert the daily_summary for date_str (YYYY-MM-DD)."""
    day_start = f"{date_str}T00:00:00"
    day_end = f"{date_str}T23:59:59.999999"

    total = conn.execute(
        "SELECT COUNT(*) FROM visits WHERE timestamp BETWEEN ? AND ?",
        (day_start, day_end),
    ).fetchone()[0]

    unique = conn.execute(
        "SELECT COUNT(DISTINCT species) FROM visits WHERE timestamp BETWEEN ? AND ? AND species != 'Unknown'",
        (day_start, day_end),
    ).fetchone()[0]

    squirrels = conn.execute(
        "SELECT COUNT(*) FROM visits WHERE timestamp BETWEEN ? AND ? AND is_squirrel = 1",
        (day_start, day_end),
    ).fetchone()[0]

    rare_rows = conn.execute(
        "SELECT DISTINCT common_name FROM visits WHERE timestamp BETWEEN ? AND ? AND is_rare = 1",
        (day_start, day_end),
    ).fetchall()
    rare_list = json.dumps([r["common_name"] for r in rare_rows])

    # Preserve existing hero_photo_path and summary_sent
    existing = conn.execute(
        "SELECT hero_photo_path, summary_sent FROM daily_summary WHERE date = ?",
        (date_str,),
    ).fetchone()
    hero = existing["hero_photo_path"] if existing else None
    sent = existing["summary_sent"] if existing else 0

    conn.execute(
        """
        INSERT INTO daily_summary (date, total_visits, unique_species, squirrel_visits,
                                   rare_species, hero_photo_path, summary_sent)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(date) DO UPDATE SET
            total_visits = excluded.total_visits,
            unique_species = excluded.unique_species,
            squirrel_visits = excluded.squirrel_visits,
            rare_species = excluded.rare_species,
            hero_photo_path = COALESCE(daily_summary.hero_photo_path, excluded.hero_photo_path),
            summary_sent = daily_summary.summary_sent
        """,
        (date_str, total, unique, squirrels, rare_list, hero, sent),
    )
    conn.commit()
    logger.debug("Upserted daily_summary for %s", date_str)


def set_daily_hero_photo(conn: sqlite3.Connection, date_str: str, photo_path: str) -> None:
    """Set hero_photo_path for a day if not already set."""
    conn.execute(
        """
        UPDATE daily_summary SET hero_photo_path = ?
        WHERE date = ? AND (hero_photo_path IS NULL OR hero_photo_path = '')
        """,
        (photo_path, date_str),
    )
    conn.commit()


def get_today_stats(conn: sqlite3.Connection) -> dict:
    """Return dict with today's stats."""
    today = date.today().isoformat()
    row = conn.execute(
        "SELECT * FROM daily_summary WHERE date = ?", (today,)
    ).fetchone()
    if row:
        result = dict(row)
        result["rare_species"] = json.loads(result.get("rare_species") or "[]")
        return result
    return {
        "date": today,
        "total_visits": 0,
        "unique_species": 0,
        "squirrel_visits": 0,
        "rare_species": [],
        "hero_photo_path": None,
        "summary_sent": 0,
    }


def get_recent_visits(conn: sqlite3.Connection, limit: int = 20, date_filter: str = None) -> list[dict]:
    """Return last N visits as list of dicts, optionally filtered by date."""
    if date_filter:
        day_start = f"{date_filter}T00:00:00"
        day_end = f"{date_filter}T23:59:59.999999"
        rows = conn.execute(
            "SELECT * FROM visits WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp DESC LIMIT ?",
            (day_start, day_end, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM visits ORDER BY timestamp DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_species_frequency(conn: sqlite3.Connection) -> list[dict]:
    """Return all species ordered by total_visits desc."""
    rows = conn.execute(
        "SELECT * FROM species_stats ORDER BY total_visits DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def get_rare_archive(conn: sqlite3.Connection) -> list[dict]:
    """Return all visits where is_rare=1, ordered by timestamp desc."""
    rows = conn.execute(
        "SELECT * FROM visits WHERE is_rare = 1 ORDER BY timestamp DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def get_rare_species_with_stats(conn: sqlite3.Connection) -> list[dict]:
    """Return species_stats for species that have ever had a rare visit."""
    rows = conn.execute(
        """
        SELECT ss.* FROM species_stats ss
        WHERE EXISTS (
            SELECT 1 FROM visits v WHERE v.species = ss.species AND v.is_rare = 1
        )
        ORDER BY ss.last_seen DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_daily_history(conn: sqlite3.Connection, days: int = 30) -> list[dict]:
    """Return last N daily summaries ordered by date desc."""
    rows = conn.execute(
        "SELECT * FROM daily_summary ORDER BY date DESC LIMIT ?", (days,)
    ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["rare_species"] = json.loads(d.get("rare_species") or "[]")
        result.append(d)
    return result


def get_unsent_summary(conn: sqlite3.Connection, date_str: str) -> Optional[dict]:
    """Return daily_summary for date if not sent, else None."""
    row = conn.execute(
        "SELECT * FROM daily_summary WHERE date = ? AND summary_sent = 0", (date_str,)
    ).fetchone()
    if row:
        d = dict(row)
        d["rare_species"] = json.loads(d.get("rare_species") or "[]")
        return d
    return None


def mark_summary_sent(conn: sqlite3.Connection, date_str: str) -> None:
    """Set summary_sent=1 for the given date."""
    conn.execute(
        "UPDATE daily_summary SET summary_sent = 1 WHERE date = ?", (date_str,)
    )
    conn.commit()
    logger.info("Marked daily summary sent for %s", date_str)
