"""FastAPI web application for BirdWatch dashboard."""

import logging
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def _find_config() -> Path:
    """Walk up from web/app.py to find config.yaml, or use BIRDWATCH_CONFIG env var."""
    env_path = os.environ.get("BIRDWATCH_CONFIG")
    if env_path:
        return Path(env_path)
    # Walk up from this file's directory
    here = Path(__file__).resolve().parent
    for candidate in [here, here.parent, here.parent.parent]:
        cfg = candidate / "config.yaml"
        if cfg.exists():
            return cfg
    raise FileNotFoundError("config.yaml not found. Set BIRDWATCH_CONFIG env var.")


def _load_config() -> dict:
    cfg_path = _find_config()
    with open(cfg_path) as f:
        return yaml.safe_load(f)


_CONFIG = _load_config()
_PROJECT_ROOT = _find_config().parent

# ---------------------------------------------------------------------------
# Database dependency
# ---------------------------------------------------------------------------

def _get_db_path() -> str:
    raw = _CONFIG["storage"]["db_path"]
    p = Path(raw)
    if not p.is_absolute():
        p = _PROJECT_ROOT / p
    return str(p)


def _open_db() -> sqlite3.Connection:
    """Open a plain connection — schema is initialized once at startup."""
    conn = sqlite3.connect(_get_db_path(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def get_db() -> sqlite3.Connection:
    """FastAPI dependency: yields a per-request DB connection."""
    conn = _open_db()
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

_WEB_DIR = Path(__file__).resolve().parent
_TEMPLATES_DIR = _WEB_DIR / "templates"
_STATIC_DIR = _WEB_DIR / "static"
_PHOTOS_DIR = _PROJECT_ROOT / _CONFIG["storage"]["photos_dir"]

app = FastAPI(title="BirdWatch", docs_url="/api/docs")


@app.on_event("startup")
async def _init_schema() -> None:
    """Initialize DB schema once at startup instead of on every request."""
    from storage.database import init_db
    conn = init_db(_get_db_path())
    conn.close()
    logger.info("Database schema initialized")

# Serve photos
if _PHOTOS_DIR.exists():
    app.mount("/photos", StaticFiles(directory=str(_PHOTOS_DIR)), name="photos")
else:
    logger.warning("Photos directory %s does not exist yet — /photos mount skipped", _PHOTOS_DIR)

# Serve static files (CSS, JS, etc.) if the directory exists
_STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


# ---------------------------------------------------------------------------
# Template helpers
# ---------------------------------------------------------------------------

def _photo_url(photo_path: Optional[str]) -> str:
    """Convert a stored photo path to a URL, validating it stays inside the photos directory."""
    if not photo_path:
        return ""
    resolved = Path(photo_path).resolve()
    photos_root = _PHOTOS_DIR.resolve()
    # Reject any path that resolves outside the photos directory
    try:
        resolved.relative_to(photos_root)
    except ValueError:
        logger.warning("Photo path outside photos directory (rejected): %s", photo_path)
        return ""
    # Build the URL sub-path relative to the photos root
    sub = resolved.relative_to(photos_root)
    return f"/photos/{sub.as_posix()}"


# Register as a Jinja2 global
templates.env.globals["photo_url"] = _photo_url


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    date: Optional[str] = None,
    db: sqlite3.Connection = Depends(get_db),
):
    from storage import database as dbmod

    # Validate date format to prevent unexpected query patterns
    if date is not None:
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            date = None

    today_stats = dbmod.get_today_stats(db)
    recent_visits = dbmod.get_recent_visits(db, limit=20, date_filter=date)

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "stats": today_stats,
            "recent_visits": recent_visits,
            "city": _CONFIG["location"]["city"],
            "date_filter": date,
        },
    )


@app.get("/history", response_class=HTMLResponse)
async def history(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
):
    from storage import database as dbmod

    summaries = dbmod.get_daily_history(db, days=30)
    return templates.TemplateResponse(
        "history.html",
        {
            "request": request,
            "summaries": summaries,
            "city": _CONFIG["location"]["city"],
        },
    )


@app.get("/archive", response_class=HTMLResponse)
async def archive(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
):
    from storage import database as dbmod

    rare_species = dbmod.get_rare_species_with_stats(db)
    return templates.TemplateResponse(
        "archive.html",
        {
            "request": request,
            "rare_species": rare_species,
            "city": _CONFIG["location"]["city"],
        },
    )


@app.get("/species", response_class=HTMLResponse)
async def species_page(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
):
    from storage import database as dbmod

    all_species = dbmod.get_species_frequency(db)
    rare_threshold = _CONFIG["rare_bird"]["threshold_visits_30_days"]
    return templates.TemplateResponse(
        "species.html",
        {
            "request": request,
            "species_list": all_species,
            "rare_threshold": rare_threshold,
            "city": _CONFIG["location"]["city"],
        },
    )


@app.get("/api/stats")
async def api_stats(db: sqlite3.Connection = Depends(get_db)):
    from storage import database as dbmod

    return dbmod.get_today_stats(db)


@app.get("/api/recent")
async def api_recent(db: sqlite3.Connection = Depends(get_db)):
    from storage import database as dbmod

    visits = dbmod.get_recent_visits(db, limit=20)
    # Add photo URLs
    for v in visits:
        v["photo_url"] = _photo_url(v.get("photo_path"))
    return visits


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.get("/health")
async def health():
    return {"status": "ok", "project": "BirdWatch"}
