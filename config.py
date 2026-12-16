from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

DATA_DIR = Path(os.getenv("DATA_DIR", "./data")).resolve()
IMAGES_DIR = DATA_DIR / "images"
VIDEOS_DIR = DATA_DIR / "videos"
EXPORTS_DIR = DATA_DIR / "exports"
LOGS_DIR = DATA_DIR / "logs"
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/bot_affiliate"
)
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"
TIKTOK_PROFILE_DIR = DATA_DIR / "tiktok_profile"

import logging
from logging.handlers import RotatingFileHandler

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "gemini-2.5-pro")
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "anthropic").strip().lower()
AGY_BIN = os.getenv("AGY_BIN", "agy").strip() or "agy"
AGY_MODEL = os.getenv("AGY_MODEL", "").strip()
AGY_EFFORT = os.getenv("AGY_EFFORT", "").strip()
SCRAPE_DELAY_MIN = float(os.getenv("SCRAPE_DELAY_MIN", "3"))
SCRAPE_DELAY_MAX = float(os.getenv("SCRAPE_DELAY_MAX", "8"))
MAX_IMAGES = int(os.getenv("MAX_IMAGES", "20"))
WEB_PORT = int(os.getenv("WEB_PORT", "8000"))
TIKTOK_HEADLESS = os.getenv("TIKTOK_HEADLESS", "0").strip().lower() in ("1", "true", "yes", "on")
TIKTOK_AI_LABEL = os.getenv("TIKTOK_AI_LABEL", "1").strip().lower() in ("1", "true", "yes", "on")
TIKTOK_CHROME_CDP_URL = os.getenv("TIKTOK_CHROME_CDP_URL", "").strip()
TIKTOK_UPLOAD_DELAY_MIN = float(os.getenv("TIKTOK_UPLOAD_DELAY_MIN", "15"))
TIKTOK_UPLOAD_DELAY_MAX = float(os.getenv("TIKTOK_UPLOAD_DELAY_MAX", "45"))
FLOW_BURN_TEXT = os.getenv("FLOW_BURN_TEXT", "1").strip().lower() in ("1", "true", "yes", "on")
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "EXAVITQu4vr4xnSDxMaL").strip()
ELEVENLABS_MODEL_ID = os.getenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2").strip()
TTS_PROVIDER = os.getenv("TTS_PROVIDER", "elevenlabs").strip().lower()
GEMINI_TTS_MODEL = os.getenv("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts").strip()
GEMINI_TTS_VOICE = os.getenv("GEMINI_TTS_VOICE", "Kore").strip()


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


def get_elevenlabs_api_key() -> str:
    key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    if not key:
        raise ValueError("ELEVENLABS_API_KEY belum disetel. Isi di file .env untuk voiceover otomatis.")
    return key


def get_gemini_api_key() -> str:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise ValueError("GEMINI_API_KEY belum disetel. Isi di file .env untuk Gemini TTS.")
    return key


def get_tts_provider() -> str:
    val = os.getenv("TTS_PROVIDER", TTS_PROVIDER).strip().lower()
    return val if val in ("elevenlabs", "gemini") else "elevenlabs"


def get_llm_provider() -> str:
    """Ambil penyedia LLM aktif: 'anthropic' (API/proxy seperti 9router) atau 'agy' (Antigravity CLI)."""
    val = os.getenv("LLM_PROVIDER", LLM_PROVIDER).strip().lower()
    return val if val in ("anthropic", "agy") else "anthropic"


def get_agy_bin() -> str:
    return os.getenv("AGY_BIN", AGY_BIN).strip() or "agy"


def get_agy_model() -> str:
    return os.getenv("AGY_MODEL", AGY_MODEL).strip()


def get_agy_effort() -> str:
    return os.getenv("AGY_EFFORT", AGY_EFFORT).strip()
