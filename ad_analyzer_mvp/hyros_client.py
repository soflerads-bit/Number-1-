"""Hyros REST API client.

Hyros already joins Meta ad spend with its own attribution, so a single
ad-level attribution report supplies almost the whole report this pipeline
needs: spend, CTR, clicks, leads, book events and revenue, per ad.

The request contract and response field names below were taken from live
responses off the Hyros connector, so they are known-good. The transport
details -- base URL and auth header -- are configurable because they could not
be verified against the official API reference from this environment; see
``check_connection`` for a one-call way to confirm them.
"""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta

import pandas as pd
import requests

import config

log = logging.getLogger(__name__)

REQUEST_TIMEOUT = 60
MAX_RETRIES = 4
RETRY_BACKOFF = 2.0

# Metrics requested per ad. BOOK_EVENT_FIELD is appended by the caller so the
# chosen book-event definition is always fetched.
REPORT_FIELDS = [
    "NAME",
    "PARENT_NAME",
    "COST",
    "CTR",
    "CLICKS",
    "LEADS",
    "REVENUE",
]

# Hyros response key -> internal column name used by data_processor.
FIELD_MAP = {
    "id": "ad_id",
    "name": "ad_name",
    "parentName": "campaign_name",
    "cost": "spend",
    "ctr": "ctr",
    "clicks": "clicks",
    "leads": "meta_leads",
    "revenue": "revenue",
}

# The book-event metric chosen in config, mapped to its response key.
BOOK_EVENT_KEYS = {
    "CALLS": "calls",
    "UNIQUE_CALLS": "uniqueCalls",
    "QUALIFIED_CALLS": "qualifiedCalls",
}


class HyrosClientError(RuntimeError):
    """Raised when Hyros cannot be reached or returns an unusable response."""


def default_window(days: int | None = None) -> tuple[str, str]:
    """Return (start, end) as ISO dates for the trailing ``days`` window.

    The end date is *yesterday* in the account timezone, not today: Hyros
    rejects future dates, and the account timezone can be a full day behind
    UTC (Sophie Society runs at -10:00), so "today" is not a safe end date.
    """
    days = config.HYROS_LOOKBACK_DAYS if days is None else days
    offset = timedelta(hours=config.HYROS_ACCOUNT_UTC_OFFSET_HOURS)
    account_today = (pd.Timestamp.now("UTC") + offset).date()
    end = account_today - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


class HyrosClient:
    """Read-only client for the Hyros attribution reports."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        auth_header: str | None = None,
    ):
        self.api_key = api_key if api_key is not None else config.HYROS_API_KEY
        self.base_url = (base_url or config.HYROS_API_BASE_URL).rstrip("/")
        self.auth_header = auth_header or config.HYROS_AUTH_HEADER
        self._session: requests.Session | None = None

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _get_session(self) -> requests.Session:
        if self._session is None:
            session = requests.Session()
            session.headers.update(
                {self.auth_header: self.api_key, "Accept": "application/json"}
            )
            self._session = session
        return self._session

    def _request(self, path: str, params: dict) -> dict:
        """GET with retry on transport errors and 5xx/429."""
        if not self.configured:
            raise HyrosClientError("HYROS_API_KEY is not set")

        url = f"{self.base_url}/{path.lstrip('/')}"
        last_error = None

        for attempt in range(MAX_RETRIES):
            try:
                response = self._get_session().get(
                    url, params=params, timeout=REQUEST_TIMEOUT
                )
            except requests.RequestException as exc:
                last_error = f"could not reach Hyros: {exc}"
            else:
                if response.status_code == 200:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise HyrosClientError(
                            f"Hyros returned non-JSON from {url}: {response.text[:200]}"
                        ) from exc
                if response.status_code in (401, 403):
                    raise HyrosClientError(
                        f"Hyros rejected the API key ({response.status_code}). "
                        f"Check HYROS_API_KEY and that HYROS_AUTH_HEADER "
                        f"({self.auth_header!r}) is the header your account expects."
                    )
                if response.status_code == 404:
                    raise HyrosClientError(
                        f"Hyros returned 404 for {url}. Check HYROS_API_BASE_URL "
                        f"and the endpoint path."
                    )
                if response.status_code < 500 and response.status_code != 429:
                    raise HyrosClientError(
                        f"Hyros error {response.status_code}: {response.text[:300]}"
                    )
                last_error = f"Hyros error {response.status_code}"

            if attempt < MAX_RETRIES - 1:
                delay = RETRY_BACKOFF ** (attempt + 1)
                log.warning("%s — retrying in %.0fs", last_error, delay)
                time.sleep(delay)

        raise HyrosClientError(f"{last_error} (after {MAX_RETRIES} attempts)")

    # -- reports ------------------------------------------------------------
    def fetch_ad_report(
        self,
        ad_account_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        level: str | None = None,
        attribution_model: str | None = None,
    ) -> pd.DataFrame:
        """Fetch the ad-level attribution report, following pagination.

        Returns a DataFrame with the columns data_processor expects, already
        joined by Hyros — spend and CTR come from the ad platform, book events
        and revenue from Hyros attribution.
        """
        ad_account_id = ad_account_id or config.HYROS_AD_ACCOUNT_ID
        if not ad_account_id:
            raise HyrosClientError("HYROS_AD_ACCOUNT_ID is not set")

        if not start_date or not end_date:
            window_start, window_end = default_window()
            start_date = start_date or window_start
            end_date = end_date or window_end

        book_key = BOOK_EVENT_KEYS.get(config.BOOK_EVENT_FIELD)
        if book_key is None:
            raise HyrosClientError(
                f"BOOK_EVENT_FIELD must be one of {sorted(BOOK_EVENT_KEYS)}, "
                f"got {config.BOOK_EVENT_FIELD!r}"
            )

        fields = REPORT_FIELDS + [config.BOOK_EVENT_FIELD]
        rows: list[dict] = []
        page_id = None

        while True:
            params = {
                "attributionModel": attribution_model or config.HYROS_ATTRIBUTION_MODEL,
                "level": level or config.HYROS_LEVEL,
                "ids": ad_account_id,
                "isAdAccountId": "true",
                "timeGroupingOption": "SOURCE_LINK",
                "startDate": start_date,
                "endDate": end_date,
                "fields": ",".join(fields),
                "pageSize": config.HYROS_PAGE_SIZE,
            }
            if page_id:
                params["pageId"] = page_id

            payload = self._request(config.HYROS_REPORT_PATH, params)
            batch = payload.get("result") or []
            rows.extend(batch)
            log.info("Fetched %d ads (%d total)", len(batch), len(rows))

            page_id = payload.get("nextPageId")
            if not page_id or not batch:
                break

        df = parse_ad_report(rows, book_key)
        df.attrs["window"] = {"start": start_date, "end": end_date}
        df.attrs["ad_account_id"] = ad_account_id
        df.attrs["attribution_model"] = attribution_model or config.HYROS_ATTRIBUTION_MODEL
        df.attrs["book_event_field"] = config.BOOK_EVENT_FIELD
        log.info(
            "Hyros report: %d ads, %s to %s, %s attribution, book events = %s",
            len(df),
            start_date,
            end_date,
            df.attrs["attribution_model"],
            config.BOOK_EVENT_FIELD,
        )
        return df

    def check_connection(self) -> str:
        """One small request, to confirm base URL, header and key are right."""
        start, end = default_window(days=7)
        df = self.fetch_ad_report(start_date=start, end_date=end)
        return (
            f"OK — {len(df)} ads for {start}..{end}, "
            f"{df['spend'].sum():,.2f} spend, "
            f"{int(df['book_events'].sum())} book events"
        )


def parse_ad_report(rows: list[dict], book_key: str) -> pd.DataFrame:
    """Turn raw Hyros report rows into the pipeline's column layout.

    Hyros returns ``null`` for any metric that does not apply to a row, so
    every numeric column is coerced and null-filled here rather than at the
    point of use.
    """
    columns = list(FIELD_MAP.values()) + ["book_events", "media_url"]
    if not rows:
        return pd.DataFrame(columns=columns)

    records = []
    for row in rows:
        record = {internal: row.get(key) for key, internal in FIELD_MAP.items()}
        record["book_events"] = row.get(book_key)
        # Hyros holds no creative asset; media_url is filled in from Meta.
        record["media_url"] = ""
        records.append(record)

    df = pd.DataFrame.from_records(records)
    df["ad_id"] = df["ad_id"].astype(str).str.strip()
    df["ad_name"] = df["ad_name"].fillna("(unnamed ad)").astype(str).str.strip()
    df["campaign_name"] = df["campaign_name"].fillna("").astype(str)
    for column in ("spend", "ctr", "clicks", "meta_leads", "book_events", "revenue"):
        df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0.0)
    return df[columns + ["campaign_name"]]
