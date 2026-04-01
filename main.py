#!/usr/bin/env python3
"""BirdWatch capture pipeline. Run on Raspberry Pi."""

import argparse
import logging
import os
import signal
import sys
import time
from pathlib import Path

import yaml


# ---------------------------------------------------------------------------
# Logging setup (must happen before any module import that logs)
# ---------------------------------------------------------------------------

def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_config(config_path: str) -> dict:
    path = Path(config_path)
    if not path.is_absolute():
        # Resolve relative to the project root (directory of this script)
        path = Path(__file__).resolve().parent / path
    with open(path) as f:
        return yaml.safe_load(f)


# ---------------------------------------------------------------------------
# Component factory helpers
# ---------------------------------------------------------------------------

def build_components(config: dict, mock: bool):
    """Instantiate all pipeline components. Returns a tuple of objects."""
    logger = logging.getLogger("main")

    # --- Database ---
    from storage.database import init_db

    db_path = config["storage"]["db_path"]
    if not Path(db_path).is_absolute():
        db_path = str(Path(__file__).resolve().parent / db_path)
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    db_conn = init_db(db_path)
    logger.info("Database ready at %s", db_path)

    # Ensure photos directory exists
    photos_dir = config["storage"]["photos_dir"]
    if not Path(photos_dir).is_absolute():
        photos_dir = str(Path(__file__).resolve().parent / photos_dir)
    Path(photos_dir).mkdir(parents=True, exist_ok=True)
    config["storage"]["photos_dir"] = photos_dir  # store absolute path
    logger.info("Photos directory: %s", photos_dir)

    # --- Animal Detector ---
    from detection.local_model import AnimalDetector

    det_cfg = config["detection"]
    detector = AnimalDetector(
        model_path=det_cfg["yolo_model"],
        confidence_threshold=det_cfg["confidence_threshold"],
        animal_classes=det_cfg["animal_classes"],
    )

    # --- Frame Deduplicator ---
    from detection.frame_dedup import FrameDeduplicator

    dedup = FrameDeduplicator(hamming_threshold=det_cfg["phash_threshold"])

    # --- Claude Vision Client ---
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        logger.warning("ANTHROPIC_API_KEY not set — Claude identification will fail")
    claude_cfg = config["claude"]
    from vision.claude_client import ClaudeVisionClient

    claude_client = ClaudeVisionClient(
        api_key=api_key,
        model=claude_cfg["model"],
        max_tokens=claude_cfg["max_tokens"],
    )

    # --- Pushover Notifications ---
    app_token = os.environ.get("PUSHOVER_APP_TOKEN", "")
    user_key = os.environ.get("PUSHOVER_USER_KEY", "")
    pushover_available = bool(app_token and user_key)

    from notifications.pushover_client import PushoverClient

    pushover = PushoverClient(
        app_token=app_token or "dummy",
        user_key=user_key or "dummy",
    )
    if not pushover_available:
        logger.warning("PUSHOVER_APP_TOKEN / PUSHOVER_USER_KEY not set — notifications disabled")

    # --- Notification Scheduler ---
    from notifications.scheduler import NotificationScheduler

    def db_conn_factory():
        return init_db(db_path)

    scheduler = NotificationScheduler(
        config=config,
        db_conn_factory=db_conn_factory,
        pushover_client=pushover,
    )

    # --- Photo manager (passed as a callable) ---
    from storage.photo_manager import save_photo

    return db_conn, detector, dedup, claude_client, scheduler, save_photo


# ---------------------------------------------------------------------------
# Graceful shutdown
# ---------------------------------------------------------------------------

_pipeline = None
_scheduler = None


def _handle_signal(signum, frame):
    logger = logging.getLogger("main")
    logger.info("Received signal %d — shutting down gracefully", signum)
    if _pipeline is not None:
        _pipeline.shutdown()
    if _scheduler is not None:
        _scheduler.stop()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    global _pipeline, _scheduler

    parser = argparse.ArgumentParser(
        description="BirdWatch capture pipeline",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Mock mode for development (no GPIO or real camera required)",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity",
    )
    args = parser.parse_args()

    setup_logging(args.log_level)
    logger = logging.getLogger("main")
    logger.info("BirdWatch starting (mock=%s, config=%s)", args.mock, args.config)

    # Load config
    try:
        config = load_config(args.config)
    except FileNotFoundError as exc:
        logger.critical("Config file not found: %s", exc)
        sys.exit(1)
    except Exception as exc:
        logger.critical("Failed to load config: %s", exc)
        sys.exit(1)

    # Build all components
    try:
        db_conn, detector, dedup, claude_client, scheduler, save_photo_fn = build_components(
            config, args.mock
        )
    except ImportError as exc:
        logger.critical("Missing dependency: %s", exc)
        sys.exit(1)
    except Exception as exc:
        logger.critical("Component initialisation failed: %s", exc)
        sys.exit(1)

    # Register signal handlers
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    # Start notification scheduler
    _scheduler = scheduler
    try:
        scheduler.start()
    except Exception as exc:
        logger.error("Failed to start notification scheduler: %s", exc)

    # Build and run capture pipeline
    from capture.pipeline import CapturePipeline

    _pipeline = CapturePipeline(
        config=config,
        db_conn=db_conn,
        detector=detector,
        deduplicator=dedup,
        claude_client=claude_client,
        photo_manager_fn=save_photo_fn,
        notification_scheduler=scheduler,
        mock=args.mock,
    )

    try:
        _pipeline.run()
    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt — stopping")
    except Exception as exc:
        logger.exception("Pipeline crashed: %s", exc)
        sys.exit(1)
    finally:
        scheduler.stop()
        db_conn.close()
        logger.info("BirdWatch shutdown complete")


if __name__ == "__main__":
    main()
