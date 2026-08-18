"""Verify the Hyros parsing and paging against a recorded live response."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import data_processor
import hyros_client
from hyros_client import HyrosClient, HyrosClientError, parse_ad_report

FIXTURE = json.loads((Path(__file__).parent / "fixtures/hyros_ad_report.json").read_text())


def _response(payload, status=200):
    resp = Mock()
    resp.status_code = status
    resp.json.return_value = payload
    resp.text = json.dumps(payload)
    return resp


def test_parse_real_response():
    df = parse_ad_report(FIXTURE["result"], "calls")
    assert list(df["ad_id"]) == ["6990832832542", "23861646429350604"]
    assert df.loc[0, "spend"] == 5968.360000000001
    assert df.loc[0, "book_events"] == 17
    assert df.loc[0, "meta_leads"] == 92
    assert df.loc[0, "ctr"] == 1.774
    # Hyros sends null for inapplicable metrics; they must not become NaN.
    assert df.loc[1, "book_events"] == 1
    assert (df["media_url"] == "").all()
    print("  parse: ok —", len(df), "rows,", int(df["book_events"].sum()), "book events")


def test_nulls_do_not_crash_metrics():
    df = parse_ad_report(FIXTURE["result"], "qualifiedCalls")  # all null in fixture
    scored = data_processor.build_pipeline_from_hyros(df, target_cpb=450)
    assert scored["book_events"].sum() == 0
    assert scored["cpb"].isna().all(), "zero books must give NaN CPB, not inf"
    print("  all-null book metric: ok — statuses", list(scored["status"].unique()))


def test_pagination_follows_next_page_id():
    page1 = {"result": FIXTURE["result"], "nextPageId": "abc"}
    page2 = {"result": FIXTURE["result"], "nextPageId": None}
    client = HyrosClient(api_key="k")
    with patch.object(client, "_get_session") as session:
        session.return_value.get.side_effect = [_response(page1), _response(page2)]
        df = client.fetch_ad_report("123", "2026-01-01", "2026-08-17")
    assert len(df) == 4, f"expected both pages, got {len(df)}"
    assert df.attrs["window"] == {"start": "2026-01-01", "end": "2026-08-17"}
    assert df.attrs["book_event_field"] == "CALLS"
    print("  pagination: ok —", len(df), "rows over 2 pages")


def test_auth_failure_is_actionable():
    client = HyrosClient(api_key="bad")
    with patch.object(client, "_get_session") as session:
        session.return_value.get.return_value = _response({}, status=401)
        try:
            client.fetch_ad_report("123", "2026-01-01", "2026-08-17")
        except HyrosClientError as exc:
            assert "HYROS_AUTH_HEADER" in str(exc)
            print("  401:", str(exc)[:70], "...")
            return
    raise AssertionError("401 should raise")


def test_missing_key_is_reported():
    try:
        HyrosClient(api_key="").fetch_ad_report("123", "2026-01-01", "2026-08-17")
    except HyrosClientError as exc:
        assert "HYROS_API_KEY" in str(exc)
        print("  no key:", exc)
        return
    raise AssertionError("missing key should raise")


def test_default_window_never_hits_the_future():
    import pandas as pd
    start, end = hyros_client.default_window(30)
    account_today = (pd.Timestamp.now("UTC") + pd.Timedelta(hours=-10)).date()
    assert str(account_today) > end, f"end {end} must be before account today {account_today}"
    assert (pd.Timestamp(end) - pd.Timestamp(start)).days == 29
    print(f"  window: {start} .. {end} (account today {account_today})")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"{name}:")
            fn()
    print("\nall passed")
