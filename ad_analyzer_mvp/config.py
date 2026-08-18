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

# --- Hyros API -------------------------------------------------------------
# Hyros already joins ad-platform spend with its own attribution, so one
# ad-level report replaces the Meta + Hyros CSV pair.
HYROS_API_KEY = os.getenv("HYROS_API_KEY", "")
# Transport details could not be verified against the official reference from
# the build environment — confirm both against your Hyros API settings page and
# override here if they differ. `python main.py --check-hyros` tests them.
HYROS_API_BASE_URL = os.getenv("HYROS_API_BASE_URL", "https://api.hyros.com/v1/api/v1.0")
HYROS_AUTH_HEADER = os.getenv("HYROS_AUTH_HEADER", "API-Key")
HYROS_REPORT_PATH = os.getenv("HYROS_REPORT_PATH", "attribution/report")

HYROS_AD_ACCOUNT_ID = os.getenv("HYROS_AD_ACCOUNT_ID", "")
HYROS_LEVEL = os.getenv("HYROS_LEVEL", "FACEBOOK_AD")
HYROS_ATTRIBUTION_MODEL = os.getenv("HYROS_ATTRIBUTION_MODEL", "LAST_CLICK")
HYROS_PAGE_SIZE = _env_int("HYROS_PAGE_SIZE", 250)
HYROS_LOOKBACK_DAYS = _env_int("HYROS_LOOKBACK_DAYS", 30)
# Hyros rejects future dates and reports in the account timezone, so the
# default window ends yesterday relative to that offset, not to UTC.
HYROS_ACCOUNT_UTC_OFFSET_HOURS = _env_float("HYROS_ACCOUNT_UTC_OFFSET_HOURS", -10.0)

# Which Hyros metric counts as a "book event": CALLS, UNIQUE_CALLS or
# QUALIFIED_CALLS. This changes every CPB number in the report.
BOOK_EVENT_FIELD = os.getenv("BOOK_EVENT_FIELD", "CALLS")

# --- Traffic-light thresholds ---------------------------------------------
TARGET_CPB = _env_float("TARGET_CPB", 450.0)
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
