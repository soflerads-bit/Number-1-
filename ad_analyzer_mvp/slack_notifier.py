"""Slack Incoming Webhook alerts: kill list and design briefs."""

from __future__ import annotations

import logging

import pandas as pd
import requests

import config

log = logging.getLogger(__name__)

# Slack rejects section blocks whose text exceeds 3000 characters.
SECTION_LIMIT = 2900
REQUEST_TIMEOUT = 15


class SlackNotifierError(RuntimeError):
    """Raised when a webhook is unconfigured or Slack rejects the payload."""


def _chunk(text: str, limit: int = SECTION_LIMIT) -> list[str]:
    """Split text into Slack-sized pieces, breaking on line boundaries."""
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:  # a single very long line
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            chunks.append(current)
            current = ""
        current += line
    if current.strip():
        chunks.append(current)
    return chunks or [text]


def _post(payload: dict, webhook_url: str) -> None:
    if not webhook_url:
        raise SlackNotifierError("no Slack webhook URL configured")
    try:
        response = requests.post(webhook_url, json=payload, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise SlackNotifierError(f"could not reach Slack: {exc}") from exc
    if response.status_code != 200:
        raise SlackNotifierError(
            f"Slack rejected the message ({response.status_code}): {response.text}"
        )


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def send_kill_alert(df: pd.DataFrame, webhook_url: str | None = None) -> bool:
    """Alert the buying channel about creatives to switch off now.

    Returns False (without posting) when nothing is flagged 🔴 KILL.
    """
    kills = df[df["status"] == config.STATUS_KILL]
    if kills.empty:
        log.info("No KILL creatives — skipping Slack alert")
        return False

    wasted = float(kills["spend"].sum())
    lines = []
    for _, row in kills.iterrows():
        cpb = "no books" if pd.isna(row["cpb"]) else f"CPB {row['cpb']:,.2f}"
        lines.append(
            f"• *{row['ad_name']}* (`{row['ad_id']}`)\n"
            f"   Spend {row['spend']:,.2f} · {int(row['meta_leads'])} leads · "
            f"{int(row['book_events'])} books · {cpb}\n"
            f"   _{row['status_reason']}_"
        )

    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"🔴 Turn off {len(kills)} creative(s) now",
                "emoji": True,
            },
        },
        _section(
            f"*{wasted:,.2f}* spent on ads failing the Hyros book-event bar "
            f"(target CPB {df.attrs.get('target_cpb', config.TARGET_CPB):,.2f})."
        ),
        {"type": "divider"},
    ]
    blocks.extend(_section(chunk) for chunk in _chunk("\n".join(lines)))

    _post(
        {"text": f"🔴 {len(kills)} creative(s) to kill", "blocks": blocks},
        webhook_url or config.SLACK_WEBHOOK_URL,
    )
    log.info("Sent KILL alert for %d creatives", len(kills))
    return True


def send_design_briefs(analysis: str, webhook_url: str | None = None) -> bool:
    """Post the generated creative briefs (ТЗ) to the design channel."""
    if not analysis.strip():
        log.info("Empty analysis — skipping design brief post")
        return False

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "🎨 New AI design briefs", "emoji": True},
        }
    ]
    blocks.extend(_section(chunk) for chunk in _chunk(analysis))

    _post(
        {"text": "🎨 New AI design briefs", "blocks": blocks},
        webhook_url or config.SLACK_DESIGN_WEBHOOK_URL,
    )
    log.info("Sent design briefs to Slack")
    return True


def send_summary(df: pd.DataFrame, webhook_url: str | None = None) -> bool:
    """Post a one-line count of each status — useful as a daily heartbeat."""
    counts = df["status"].value_counts()
    order = [
        config.STATUS_SCALE,
        config.STATUS_ITERATE,
        config.STATUS_KILL,
        config.STATUS_MONITOR,
    ]
    parts = [f"{status} {int(counts[status])}" for status in order if status in counts]
    text = (
        f"*Creative review* — {len(df)} ads, {df['spend'].sum():,.2f} spend, "
        f"{int(df['book_events'].sum())} Hyros book events\n" + " · ".join(parts)
    )
    _post({"text": text, "blocks": [_section(text)]}, webhook_url or config.SLACK_WEBHOOK_URL)
    return True
