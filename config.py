from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

DATA_DIR = Path(os.getenv("DATA_DIR", "./data")).resolve()
IMAGES_DIR = DATA_DIR / "images"
EXPORTS_DIR = DATA_DIR / "exports"
LOGS_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "app.db"
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"

import logging
from logging.handlers import RotatingFileHandler

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "gemini-2.5-pro")
SCRAPE_DELAY_MIN = float(os.getenv("SCRAPE_DELAY_MIN", "3"))
SCRAPE_DELAY_MAX = float(os.getenv("SCRAPE_DELAY_MAX", "8"))
MAX_IMAGES = int(os.getenv("MAX_IMAGES", "20"))
WEB_PORT = int(os.getenv("WEB_PORT", "8000"))


def setup_logging() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOGS_DIR / "app.log"

    root_logger = logging.getLogger()
    if root_logger.handlers:
        return

    root_logger.setLevel(logging.INFO)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_fmt = logging.Formatter("[%(asctime)s] %(levelname)s in %(name)s: %(message)s")
    file_handler.setFormatter(file_fmt)
    root_logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_fmt = logging.Formatter("%(levelname)s: %(message)s")
    console_handler.setFormatter(console_fmt)
    console_handler.setLevel(logging.WARNING)
    root_logger.addHandler(console_handler)


def get_anthropic_api_key() -> str:
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise ValueError("ANTHROPIC_API_KEY belum disetel. Buat file .env atau set variabel lingkungan.")
    return key


def get_anthropic_base_url() -> str | None:
    base_url = os.getenv("ANTHROPIC_BASE_URL", "").strip()
    return base_url if base_url else None
