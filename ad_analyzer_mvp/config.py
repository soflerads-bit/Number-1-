"""Constants and threshold settings for the ad analyzer pipeline.

Everything configurable lives here. Values come from the environment (loaded
from a local ``.env`` file when present) and fall back to sane MVP defaults so
the data-matching pipeline can be exercised with no credentials at all.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None


def _env_int(name: str, default: int) -> int:
    return int(_env_float(name, default))


def _env_path(name: str, default: str) -> Path:
    raw = os.getenv(name) or default
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


# --- Credentials -----------------------------------------------------------
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
# Design briefs can go to their own channel; falls back to the main webhook.
SLACK_DESIGN_WEBHOOK_URL = os.getenv("SLACK_DESIGN_WEBHOOK_URL") or SLACK_WEBHOOK_URL
GOOGLE_SHEETS_CREDENTIALS = os.getenv("GOOGLE_SHEETS_CREDENTIALS", "")

# --- Claude ----------------------------------------------------------------
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5")
CLAUDE_MAX_TOKENS = _env_int("CLAUDE_MAX_TOKENS", 8000)

CLAUDE_SYSTEM_PROMPT = (
    "You are an expert Media Buyer. Analyze these Winning (Scale) and Losing "
    "(Kill) ad creatives. Identify top 3 visual/text hooks driving actual Book "
    "Events. Identify top 3 anti-patterns wasting spend. Generate 3 concrete "
    "design briefs (ТЗ) for new ad variations based on the high-converting "
    "patterns."
)

# --- Google Sheets ---------------------------------------------------------
GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "")
SHEET_TAB_RAW = os.getenv("SHEET_TAB_RAW", "Raw & Statuses")
SHEET_TAB_BRIEFS = os.getenv("SHEET_TAB_BRIEFS", "AI Briefs")

# --- Input data ------------------------------------------------------------
META_CSV_PATH = _env_path("META_CSV_PATH", "data/meta_ads_sample.csv")
HYROS_CSV_PATH = _env_path("HYROS_CSV_PATH", "data/hyros_book_events_sample.csv")

# --- Traffic-light thresholds ---------------------------------------------
TARGET_CPB = _env_float("TARGET_CPB", 100.0)
KILL_SPEND_MULTIPLIER = _env_float("KILL_SPEND_MULTIPLIER", 2.0)
KILL_CPB_MULTIPLIER = _env_float("KILL_CPB_MULTIPLIER", 1.5)
SCALE_MIN_BOOKS = _env_int("SCALE_MIN_BOOKS", 2)
ITERATE_CTR_PERCENTILE = _env_float("ITERATE_CTR_PERCENTILE", 0.80)

# --- Statuses --------------------------------------------------------------
STATUS_KILL = "🔴 KILL"
STATUS_SCALE = "🟢 SCALE"
STATUS_ITERATE = "🟡 ITERATE"
STATUS_MONITOR = "⚪ MONITOR"

# Creatives in these statuses are the ones sent to Claude Vision.
VISION_STATUSES = (STATUS_SCALE, STATUS_KILL)

# --- Output ----------------------------------------------------------------
# Column order written to the "Raw & Statuses" tab. Keys are internal column
# names produced by data_processor; values are the human-facing headers.
SHEET_COLUMNS: dict[str, str] = {
    "ad_name": "Ad Name",
    "spend": "Spend",
    "meta_leads": "Meta Leads",
    "book_events": "Hyros Books",
    "cpb": "Cost/Book",
    "status": "Status",
}

# Image extensions Claude can read directly. Anything else (mp4, mov, ...) is
# passed to the model as a text reference instead of an image block.
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
