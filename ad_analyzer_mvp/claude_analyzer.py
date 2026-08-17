"""Anthropic Vision integration: turn winning/losing creatives into briefs."""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import pandas as pd

import config

log = logging.getLogger(__name__)


class ClaudeAnalyzerError(RuntimeError):
    """Raised when the creative analysis could not be produced."""


def _is_image_url(url: str) -> bool:
    if not url:
        return False
    path = urlparse(url).path.lower()
    return path.endswith(config.IMAGE_EXTENSIONS)


def select_creatives(df: pd.DataFrame) -> pd.DataFrame:
    """Pick the creatives worth analysing — the 🟢 SCALE and 🔴 KILL ones."""
    return df[df["status"].isin(config.VISION_STATUSES)].copy()


def _describe(row: pd.Series) -> str:
    cpb = "n/a (0 books)" if pd.isna(row["cpb"]) else f"{row['cpb']:.2f}"
    cpl = "n/a (0 leads)" if pd.isna(row["cpl"]) else f"{row['cpl']:.2f}"
    book_rate = "n/a" if pd.isna(row["book_rate"]) else f"{row['book_rate']:.1f}%"
    return (
        f"{row['status']} | {row['ad_name']} (Ad ID {row['ad_id']})\n"
        f"  Spend {row['spend']:,.2f} | CTR {row['ctr']:.2f}% | "
        f"Meta leads {int(row['meta_leads'])} | Hyros book events "
        f"{int(row['book_events'])}\n"
        f"  CPL {cpl} | Cost per book {cpb} | Book rate {book_rate}\n"
        f"  Why: {row['status_reason']}"
    )


def build_message_content(df: pd.DataFrame) -> list[dict]:
    """Build the multimodal user content: one image + one caption per creative.

    Media that is not a still image (video files, or URLs behind a login) is
    passed as a text reference only — the Messages API takes image blocks, not
    video, so a frame would have to be extracted first.
    """
    content: list[dict] = [
        {
            "type": "text",
            "text": (
                f"Target cost per book: {df.attrs.get('target_cpb', config.TARGET_CPB):,.2f}. "
                f"{len(df)} creatives follow, each as an image (where available) "
                "immediately followed by its performance data. Book events come "
                "from Hyros attribution and are the metric that matters — Meta "
                "leads are a leading indicator only."
            ),
        }
    ]

    non_image = []
    for _, row in df.iterrows():
        if _is_image_url(row["media_url"]):
            content.append(
                {"type": "image", "source": {"type": "url", "url": row["media_url"]}}
            )
        elif row["media_url"]:
            non_image.append(f"{row['ad_name']}: {row['media_url']}")
        content.append({"type": "text", "text": _describe(row)})

    if non_image:
        content.append(
            {
                "type": "text",
                "text": (
                    "The following creatives are video or non-image assets and "
                    "could not be attached as images; judge them from their ad "
                    "names and metrics only:\n" + "\n".join(non_image)
                ),
            }
        )
    return content


def analyze_creatives(df: pd.DataFrame, model: str | None = None) -> str:
    """Send SCALE + KILL creatives to Claude and return the analysis text.

    Raises ``ClaudeAnalyzerError`` when there is nothing to analyse, no API key
    is configured, or the API call fails.
    """
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise ClaudeAnalyzerError(
            "anthropic package is not installed — run `pip install -r requirements.txt`"
        ) from exc

    if not config.ANTHROPIC_API_KEY:
        raise ClaudeAnalyzerError("ANTHROPIC_API_KEY is not set")

    creatives = select_creatives(df)
    if creatives.empty:
        raise ClaudeAnalyzerError("no SCALE or KILL creatives to analyse")

    creatives.attrs.update(df.attrs)
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    log.info(
        "Sending %d creatives to %s for vision analysis",
        len(creatives),
        model or config.CLAUDE_MODEL,
    )

    try:
        response = client.messages.create(
            model=model or config.CLAUDE_MODEL,
            max_tokens=config.CLAUDE_MAX_TOKENS,
            system=config.CLAUDE_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": build_message_content(creatives)}],
        )
    except anthropic.AuthenticationError as exc:
        raise ClaudeAnalyzerError("ANTHROPIC_API_KEY was rejected") from exc
    except anthropic.RateLimitError as exc:
        raise ClaudeAnalyzerError("rate limited by the Anthropic API") from exc
    except anthropic.APIStatusError as exc:
        raise ClaudeAnalyzerError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise ClaudeAnalyzerError("could not reach the Anthropic API") from exc

    if response.stop_reason == "refusal":
        raise ClaudeAnalyzerError("the model declined to analyse these creatives")

    text = "\n".join(block.text for block in response.content if block.type == "text").strip()
    if not text:
        raise ClaudeAnalyzerError("the model returned no text")
    return text
