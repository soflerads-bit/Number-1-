"""Data ingestion, Meta<->Hyros matching, metrics and traffic-light rules."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import numpy as np
import pandas as pd

import config

log = logging.getLogger(__name__)

# CSV headers are normalised (lowercase, non-alphanumerics -> "_") and then
# resolved through these aliases, so "Ad ID", "ad_id" and "adid" all work.
META_ALIASES = {
    "ad_id": "ad_id",
    "adid": "ad_id",
    "ad_name": "ad_name",
    "adname": "ad_name",
    "spend": "spend",
    "amount_spent": "spend",
    "cost": "spend",
    "ctr": "ctr",
    "ctr_all": "ctr",
    "meta_leads": "meta_leads",
    "leads": "meta_leads",
    "results": "meta_leads",
    "media_url": "media_url",
    "creative_url": "media_url",
    "image_url": "media_url",
}

HYROS_ALIASES = {
    "ad_id": "ad_id",
    "adid": "ad_id",
    "utm_ad_id": "ad_id",
    "hyros_book_events": "book_events",
    "book_events": "book_events",
    "books": "book_events",
    "calls_booked": "book_events",
    "revenue": "revenue",
    "hyros_revenue": "revenue",
    "sales": "revenue",
}

META_REQUIRED = ("ad_id", "ad_name", "spend", "ctr", "meta_leads", "media_url")
HYROS_REQUIRED = ("ad_id", "book_events")


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------
def _normalise_columns(df: pd.DataFrame, aliases: dict[str, str]) -> pd.DataFrame:
    renamed = {}
    for column in df.columns:
        key = re.sub(r"[^a-z0-9]+", "_", str(column).strip().lower()).strip("_")
        renamed[column] = aliases.get(key, key)
    return df.rename(columns=renamed)


def _require(df: pd.DataFrame, columns: tuple[str, ...], source: str) -> None:
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise ValueError(
            f"{source} is missing required column(s): {', '.join(missing)}. "
            f"Found: {', '.join(map(str, df.columns))}"
        )


def _clean_ad_id(series: pd.Series) -> pd.Series:
    """Ad IDs are identifiers, not numbers — keep them as trimmed strings.

    Pandas happily reads 12345 as an int in one file and a float in the other,
    which would silently break the join, so everything is coerced to str and
    a trailing ".0" from float parsing is stripped.
    """
    cleaned = series.astype(str).str.strip()
    return cleaned.str.replace(r"\.0$", "", regex=True)


def _to_numeric(series: pd.Series) -> pd.Series:
    """Parse numbers that may carry currency symbols, %, spaces or commas."""
    if pd.api.types.is_numeric_dtype(series):
        return series.astype(float)
    stripped = (
        series.astype(str)
        .str.replace(r"[^\d.,\-]", "", regex=True)
        .str.replace(",", "", regex=False)
    )
    return pd.to_numeric(stripped, errors="coerce")


def load_meta_csv(path: Path | str) -> pd.DataFrame:
    """Load the Meta Ads export: Ad ID, Ad Name, Spend, CTR, Leads, Media URL."""
    df = _normalise_columns(pd.read_csv(path, dtype=str), META_ALIASES)
    _require(df, META_REQUIRED, f"Meta CSV ({path})")

    df = df[list(META_REQUIRED)].copy()
    df["ad_id"] = _clean_ad_id(df["ad_id"])
    df["ad_name"] = df["ad_name"].astype(str).str.strip()
    df["media_url"] = df["media_url"].fillna("").astype(str).str.strip()
    for column in ("spend", "ctr", "meta_leads"):
        df[column] = _to_numeric(df[column]).fillna(0.0)

    if df["ad_id"].duplicated().any():
        dupes = df.loc[df["ad_id"].duplicated(), "ad_id"].tolist()
        log.warning("Meta CSV has duplicate Ad IDs, aggregating: %s", dupes)
        df = _aggregate_meta_duplicates(df)

    log.info("Loaded %d Meta rows from %s", len(df), path)
    return df


def _aggregate_meta_duplicates(df: pd.DataFrame) -> pd.DataFrame:
    """Collapse repeated Ad IDs (e.g. one row per day) into a single row.

    Spend and leads are summed; CTR is re-weighted by spend so a low-spend day
    cannot drag the average around.
    """
    df = df.copy()
    df["_ctr_weight"] = df["ctr"] * df["spend"]
    grouped = df.groupby("ad_id", as_index=False).agg(
        ad_name=("ad_name", "first"),
        spend=("spend", "sum"),
        meta_leads=("meta_leads", "sum"),
        media_url=("media_url", "first"),
        _ctr_weight=("_ctr_weight", "sum"),
        _ctr_mean=("ctr", "mean"),
    )
    grouped["ctr"] = np.where(
        grouped["spend"] > 0, grouped["_ctr_weight"] / grouped["spend"], grouped["_ctr_mean"]
    )
    return grouped[list(META_REQUIRED)]


def load_hyros_csv(path: Path | str) -> pd.DataFrame:
    """Load the Hyros export: Ad ID (from UTMs), Book Events, Revenue."""
    df = _normalise_columns(pd.read_csv(path, dtype=str), HYROS_ALIASES)
    _require(df, HYROS_REQUIRED, f"Hyros CSV ({path})")

    if "revenue" not in df.columns:
        df["revenue"] = 0.0

    df = df[["ad_id", "book_events", "revenue"]].copy()
    df["ad_id"] = _clean_ad_id(df["ad_id"])
    df["book_events"] = _to_numeric(df["book_events"]).fillna(0.0)
    df["revenue"] = _to_numeric(df["revenue"]).fillna(0.0)

    # Hyros reports one row per attributed event for some exports.
    df = df.groupby("ad_id", as_index=False).agg(
        book_events=("book_events", "sum"), revenue=("revenue", "sum")
    )

    log.info("Loaded %d Hyros rows from %s", len(df), path)
    return df


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------
def merge_data(meta: pd.DataFrame, hyros: pd.DataFrame) -> pd.DataFrame:
    """Join Meta and Hyros strictly on Ad ID.

    Every Meta ad is kept (a left join): an ad with no Hyros row genuinely has
    zero book events, and dropping it would hide exactly the spend we want to
    kill. Hyros rows with no matching Meta ad are reported and discarded —
    they carry no spend, so no metric can be computed for them.
    """
    merged = meta.merge(hyros, on="ad_id", how="left", indicator=True)
    merged["book_events"] = merged["book_events"].fillna(0.0)
    merged["revenue"] = merged["revenue"].fillna(0.0)

    matched = int((merged["_merge"] == "both").sum())
    meta_only = int((merged["_merge"] == "left_only").sum())
    hyros_only = sorted(set(hyros["ad_id"]) - set(meta["ad_id"]))

    log.info(
        "Matched %d/%d Meta ads to Hyros; %d Meta ads with no Hyros rows; "
        "%d Hyros ad ids with no Meta spend%s",
        matched,
        len(merged),
        meta_only,
        len(hyros_only),
        f" ({', '.join(hyros_only)})" if hyros_only else "",
    )

    merged.attrs["match_summary"] = {
        "meta_rows": len(meta),
        "hyros_rows": len(hyros),
        "matched": matched,
        "meta_only": meta_only,
        "hyros_only": hyros_only,
    }
    return merged.drop(columns="_merge")


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------
def _safe_divide(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    """Divide, returning NaN instead of inf where the denominator is zero."""
    return np.divide(
        numerator.astype(float),
        denominator.astype(float),
        out=np.full(len(numerator), np.nan),
        where=denominator.astype(float) > 0,
    )


def calculate_metrics(df: pd.DataFrame) -> pd.DataFrame:
    """Add CPL, CPB, Book Rate and ROAS.

    CPL and CPB are NaN (not infinity) when the denominator is zero — "no
    books yet" is a different statement from "infinitely expensive book", and
    the classifier relies on that distinction.
    """
    df = df.copy()
    df["cpl"] = _safe_divide(df["spend"], df["meta_leads"])
    df["cpb"] = _safe_divide(df["spend"], df["book_events"])
    df["book_rate"] = _safe_divide(df["book_events"], df["meta_leads"]) * 100
    df["roas"] = _safe_divide(df["revenue"], df["spend"])
    return df


# --------------------------------------------------------------------------
# Classification ("traffic light" rules)
# --------------------------------------------------------------------------
def classify(df: pd.DataFrame, target_cpb: float | None = None) -> pd.DataFrame:
    """Assign 🔴 KILL / 🟢 SCALE / 🟡 ITERATE / ⚪ MONITOR per creative.

    Rules are evaluated in priority order — KILL, then SCALE, then ITERATE —
    so an ad can only carry one status.

    * KILL    — spend has run past ``KILL_SPEND_MULTIPLIER × target`` with zero
                book events, or the ad does book but at a CPB above
                ``KILL_CPB_MULTIPLIER × target``.
    * SCALE   — CPB at or under target with at least ``SCALE_MIN_BOOKS`` books.
    * ITERATE — CTR in the top ``1 - ITERATE_CTR_PERCENTILE`` slice but still
                zero books: the hook lands, the offer does not.

    Note the KILL cost rule is deliberately restricted to ads that *have*
    booked. Zero-book ads have an undefined CPB; they are covered by the spend
    rule, which leaves cheap high-CTR ads free to fall through to ITERATE
    instead of being killed before they have had a fair chance.
    """
    target = config.TARGET_CPB if target_cpb is None else float(target_cpb)
    df = df.copy()

    ctr_threshold = (
        float(df["ctr"].quantile(config.ITERATE_CTR_PERCENTILE)) if len(df) else 0.0
    )

    kill_on_spend = (df["spend"] > config.KILL_SPEND_MULTIPLIER * target) & (
        df["book_events"] == 0
    )
    kill_on_cpb = (df["book_events"] > 0) & (df["cpb"] > config.KILL_CPB_MULTIPLIER * target)
    scale = (df["cpb"] <= target) & (df["book_events"] >= config.SCALE_MIN_BOOKS)
    iterate = (df["ctr"] >= ctr_threshold) & (df["book_events"] == 0)

    df["status"] = np.select(
        [kill_on_spend | kill_on_cpb, scale, iterate],
        [config.STATUS_KILL, config.STATUS_SCALE, config.STATUS_ITERATE],
        default=config.STATUS_MONITOR,
    )
    df["status_reason"] = np.select(
        [kill_on_spend, kill_on_cpb, scale, iterate],
        [
            f"spend > {config.KILL_SPEND_MULTIPLIER:g}x target CPB with 0 book events",
            f"CPB above {config.KILL_CPB_MULTIPLIER:g}x target CPB",
            f"CPB at or under target with >= {config.SCALE_MIN_BOOKS} book events",
            f"CTR in top {(1 - config.ITERATE_CTR_PERCENTILE) * 100:.0f}% "
            f"(>= {ctr_threshold:.2f}) but 0 book events",
        ],
        default="within tolerance — keep monitoring",
    )

    df.attrs["ctr_threshold"] = ctr_threshold
    df.attrs["target_cpb"] = target
    return df


def build_pipeline(
    meta_path: Path | str,
    hyros_path: Path | str,
    target_cpb: float | None = None,
) -> pd.DataFrame:
    """Load -> merge -> metrics -> classify, in one call."""
    meta = load_meta_csv(meta_path)
    hyros = load_hyros_csv(hyros_path)
    merged = merge_data(meta, hyros)
    summary = merged.attrs.get("match_summary")
    result = classify(calculate_metrics(merged), target_cpb=target_cpb)
    if summary:
        result.attrs["match_summary"] = summary
    return result.sort_values("spend", ascending=False).reset_index(drop=True)


def build_pipeline_from_hyros(
    report: pd.DataFrame,
    target_cpb: float | None = None,
) -> pd.DataFrame:
    """Score an already-joined Hyros ad report.

    Hyros returns ad-platform spend and CTR alongside its own attribution, so
    the Meta/Hyros join is already done upstream — this is the same
    metrics-then-classify tail as build_pipeline, without merge_data.
    """
    result = classify(calculate_metrics(report), target_cpb=target_cpb)
    result.attrs.update(report.attrs)
    result.attrs["match_summary"] = {
        "meta_rows": len(report),
        "hyros_rows": len(report),
        "matched": len(report),
        "meta_only": 0,
        "hyros_only": [],
        "source": "hyros-api",
    }
    return result.sort_values("spend", ascending=False).reset_index(drop=True)


# --------------------------------------------------------------------------
# Presentation helpers
# --------------------------------------------------------------------------
def _format_money(value: float) -> str:
    return "—" if pd.isna(value) else f"{value:,.2f}"


def to_sheet_rows(df: pd.DataFrame) -> list[list]:
    """Render the report as header + rows for the "Raw & Statuses" tab."""
    header = list(config.SHEET_COLUMNS.values())
    rows = [header]
    for _, row in df.iterrows():
        rows.append(
            [
                row["ad_name"],
                round(float(row["spend"]), 2),
                int(row["meta_leads"]),
                int(row["book_events"]),
                "" if pd.isna(row["cpb"]) else round(float(row["cpb"]), 2),
                row["status"],
            ]
        )
    return rows


def format_console_table(df: pd.DataFrame) -> str:
    """Plain-text table for local verification of the matching logic."""
    columns = [
        ("Ad ID", lambda r: str(r["ad_id"]), 10),
        ("Ad Name", lambda r: str(r["ad_name"])[:34], 34),
        ("Spend", lambda r: _format_money(r["spend"]), 10),
        ("CTR%", lambda r: f"{r['ctr']:.2f}", 6),
        ("Leads", lambda r: f"{int(r['meta_leads'])}", 6),
        ("Books", lambda r: f"{int(r['book_events'])}", 6),
        ("CPL", lambda r: _format_money(r["cpl"]), 9),
        ("CPB", lambda r: _format_money(r["cpb"]), 9),
        ("Book%", lambda r: "—" if pd.isna(r["book_rate"]) else f"{r['book_rate']:.1f}", 7),
        ("Status", lambda r: str(r["status"]), 11),
    ]
    lines = ["  ".join(name.ljust(width) for name, _, width in columns)]
    lines.append("-" * (sum(w for _, _, w in columns) + 2 * (len(columns) - 1)))
    for _, row in df.iterrows():
        lines.append("  ".join(getter(row).ljust(width) for _, getter, width in columns))
    return "\n".join(lines)
