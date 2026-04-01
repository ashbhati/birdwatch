"""Photo storage and retention management."""

import io
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Union

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)


def _numpy_to_pil(frame: np.ndarray) -> Image.Image:
    """Convert BGR numpy array to PIL RGB image."""
    # OpenCV uses BGR; PIL uses RGB
    if frame.ndim == 3 and frame.shape[2] == 3:
        rgb = frame[:, :, ::-1]
    else:
        rgb = frame
    return Image.fromarray(rgb.astype("uint8"))


def save_photo(
    photos_dir: str,
    image_data: Union[bytes, np.ndarray],
    timestamp: datetime,
    species_slug: str,
) -> str:
    """
    Save a photo and return its relative path from the project root.

    Path pattern: data/photos/YYYY/MM/DD/HH-MM-SS_species.jpg
    """
    base = Path(photos_dir)
    year = timestamp.strftime("%Y")
    month = timestamp.strftime("%m")
    day = timestamp.strftime("%d")
    time_str = timestamp.strftime("%H-%M-%S")

    # Sanitise species slug for filesystem use
    safe_slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in species_slug)[:50]
    filename = f"{time_str}_{safe_slug}.jpg"

    save_dir = base / year / month / day
    save_dir.mkdir(parents=True, exist_ok=True)
    file_path = save_dir / filename

    if isinstance(image_data, np.ndarray):
        pil_img = _numpy_to_pil(image_data)
        pil_img.save(str(file_path), "JPEG", quality=85, optimize=True)
    elif isinstance(image_data, bytes):
        # Re-encode at quality 85 to ensure consistent compression
        pil_img = Image.open(io.BytesIO(image_data))
        if pil_img.mode != "RGB":
            pil_img = pil_img.convert("RGB")
        pil_img.save(str(file_path), "JPEG", quality=85, optimize=True)
    else:
        raise TypeError(f"Unsupported image_data type: {type(image_data)}")

    # Return relative path from project root (parent of photos_dir's parent, i.e. data/photos/...)
    # We store relative to project root so it's portable
    rel = str(Path(photos_dir) / year / month / day / filename)
    logger.debug("Saved photo to %s", rel)
    return rel


def _get_protected_paths(db_conn: sqlite3.Connection) -> set:
    """Return set of photo paths that must never be deleted."""
    protected = set()

    # All rare visit photos
    rows = db_conn.execute(
        "SELECT photo_path FROM visits WHERE is_rare = 1 AND photo_path IS NOT NULL"
    ).fetchall()
    for r in rows:
        if r[0]:
            protected.add(r[0])

    # All hero photos from daily_summary
    rows = db_conn.execute(
        "SELECT hero_photo_path FROM daily_summary WHERE hero_photo_path IS NOT NULL"
    ).fetchall()
    for r in rows:
        if r[0]:
            protected.add(r[0])

    return protected


def delete_old_photos(
    photos_dir: str,
    db_conn: sqlite3.Connection,
    retention_days: int,
) -> int:
    """
    Delete regular (non-rare) photos older than retention_days.
    Skips paths referenced as rare or hero photos.
    Returns count of deleted files.
    """
    cutoff = datetime.utcnow() - timedelta(days=retention_days)
    base = Path(photos_dir)
    protected = _get_protected_paths(db_conn)

    deleted = 0
    for jpg in base.rglob("*.jpg"):
        try:
            mtime = datetime.utcfromtimestamp(jpg.stat().st_mtime)
            if mtime >= cutoff:
                continue
            rel_path = str(jpg)
            if rel_path in protected:
                logger.debug("Skipping protected photo: %s", rel_path)
                continue
            jpg.unlink()
            deleted += 1
            logger.debug("Deleted old photo: %s", jpg)
        except OSError as exc:
            logger.warning("Could not delete %s: %s", jpg, exc)

    # Remove empty directories
    for d in sorted(base.rglob("*"), reverse=True):
        if d.is_dir():
            try:
                d.rmdir()  # only succeeds if empty
            except OSError:
                pass

    logger.info("Deleted %d old photos (older than %d days)", deleted, retention_days)
    return deleted


def get_storage_usage_gb(photos_dir: str) -> float:
    """Return total GB used by photos directory."""
    base = Path(photos_dir)
    if not base.exists():
        return 0.0
    total_bytes = sum(f.stat().st_size for f in base.rglob("*") if f.is_file())
    return total_bytes / (1024 ** 3)


def get_photo_url(photo_path: str) -> str:
    """Return URL path for serving via FastAPI (maps data/photos/... to /photos/...)."""
    if not photo_path:
        return ""
    # Strip leading "data/photos/" prefix to get the sub-path served at /photos/
    path = Path(photo_path)
    # Find the "photos" component and return everything after "data/"
    parts = path.parts
    try:
        # Find index of "photos" directory
        idx = next(i for i, p in enumerate(parts) if p == "photos")
        sub = "/".join(parts[idx:])
        return f"/{sub}"
    except StopIteration:
        return f"/photos/{path.name}"
