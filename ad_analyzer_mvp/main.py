"""Entry point: Meta spend + Hyros attribution -> statuses -> Claude -> Sheets/Slack.

Run the data-matching stage on its own (no credentials needed):

    python main.py --dry-run

Run the full pipeline once the .env is filled in:

    python main.py
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import config
import data_processor
from claude_analyzer import ClaudeAnalyzerError, analyze_creatives, select_creatives
from hyros_client import HyrosClient, HyrosClientError, default_window
from sheets_service import SheetsService, SheetsServiceError
from slack_notifier import SlackNotifierError, send_design_briefs, send_kill_alert

log = logging.getLogger("ad_analyzer")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--source",
        choices=("hyros", "csv"),
        default="hyros" if config.HYROS_API_KEY else "csv",
        help="where ad data comes from (default: hyros when HYROS_API_KEY is set)",
    )
    parser.add_argument("--start", help="window start, YYYY-MM-DD (hyros source)")
    parser.add_argument("--end", help="window end, YYYY-MM-DD (hyros source)")
    parser.add_argument(
        "--days",
        type=int,
        default=config.HYROS_LOOKBACK_DAYS,
        help=f"trailing window size when --start/--end are omitted "
        f"(default {config.HYROS_LOOKBACK_DAYS})",
    )
    parser.add_argument(
        "--ad-account", default=config.HYROS_AD_ACCOUNT_ID, help="Hyros ad account id"
    )
    parser.add_argument(
        "--check-hyros",
        action="store_true",
        help="verify the Hyros API key, base URL and header, then exit",
    )
    parser.add_argument("--meta", type=Path, default=config.META_CSV_PATH, help="Meta Ads CSV")
    parser.add_argument("--hyros", type=Path, default=config.HYROS_CSV_PATH, help="Hyros CSV")
    parser.add_argument(
        "--target-cpb",
        type=float,
        default=config.TARGET_CPB,
        help=f"target cost per Hyros book event (default {config.TARGET_CPB:g})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="only load, match and classify — no Claude, Sheets or Slack calls",
    )
    parser.add_argument("--skip-vision", action="store_true", help="skip the Claude analysis")
    parser.add_argument("--skip-sheets", action="store_true", help="skip the Google Sheets write")
    parser.add_argument("--skip-slack", action="store_true", help="skip the Slack alerts")
    parser.add_argument("--out", type=Path, help="also write the report to this CSV path")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return parser.parse_args(argv)


def print_report(report) -> None:
    summary = report.attrs.get("match_summary", {})
    window = report.attrs.get("window")
    print()
    if window:
        print(
            f"Window {window['start']} .. {window['end']} "
            f"(account tz UTC{config.HYROS_ACCOUNT_UTC_OFFSET_HOURS:+g}) · "
            f"{report.attrs.get('attribution_model', '?')} attribution · "
            f"book events = {report.attrs.get('book_event_field', '?')}"
        )
    print(data_processor.format_console_table(report))
    print()
    print(
        f"Matched {summary.get('matched', 0)}/{summary.get('meta_rows', len(report))} "
        f"Meta ads to Hyros book events."
    )
    if summary.get("hyros_only"):
        print(
            "Hyros ad ids with no matching Meta spend (ignored): "
            + ", ".join(summary["hyros_only"])
        )
    print(
        f"Target CPB {report.attrs.get('target_cpb', config.TARGET_CPB):,.2f} · "
        f"ITERATE CTR cut-off {report.attrs.get('ctr_threshold', 0):.2f}%"
    )
    counts = report["status"].value_counts()
    for status in (
        config.STATUS_SCALE,
        config.STATUS_ITERATE,
        config.STATUS_KILL,
        config.STATUS_MONITOR,
    ):
        if status in counts:
            print(f"  {status}: {int(counts[status])}")
    print()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)-7s %(name)s: %(message)s",
    )

    if args.check_hyros:
        try:
            print(HyrosClient().check_connection())
            return 0
        except HyrosClientError as exc:
            log.error("Hyros check failed: %s", exc)
            return 1

    # --- 1. Ingest, match, score, classify --------------------------------
    try:
        if args.source == "hyros":
            start, end = args.start, args.end
            if not start or not end:
                window_start, window_end = default_window(args.days)
                start, end = start or window_start, end or window_end
            raw = HyrosClient().fetch_ad_report(
                ad_account_id=args.ad_account, start_date=start, end_date=end
            )
            report = data_processor.build_pipeline_from_hyros(
                raw, target_cpb=args.target_cpb
            )
        else:
            report = data_processor.build_pipeline(
                args.meta, args.hyros, target_cpb=args.target_cpb
            )
    except HyrosClientError as exc:
        log.error("Could not fetch the Hyros report: %s", exc)
        return 1
    except (FileNotFoundError, ValueError) as exc:
        log.error("Could not build the report: %s", exc)
        return 1

    print_report(report)

    if args.out:
        report.to_csv(args.out, index=False)
        log.info("Wrote report to %s", args.out)

    if args.dry_run:
        log.info("Dry run — stopping before Claude, Sheets and Slack.")
        return 0

    # --- 2. Google Sheets, tab 1 ------------------------------------------
    sheets = SheetsService()
    if args.skip_sheets:
        log.info("Skipping Google Sheets write (--skip-sheets)")
    else:
        try:
            sheets.write_statuses(report)
        except SheetsServiceError as exc:
            log.warning("Google Sheets write skipped: %s", exc)

    # --- 3. Slack kill alert ----------------------------------------------
    if args.skip_slack:
        log.info("Skipping Slack alerts (--skip-slack)")
    else:
        try:
            send_kill_alert(report)
        except SlackNotifierError as exc:
            log.warning("Slack KILL alert skipped: %s", exc)

    # --- 4. Claude Vision on the winners and losers ------------------------
    analysis = None
    if args.skip_vision:
        log.info("Skipping Claude analysis (--skip-vision)")
    else:
        log.info("%d creatives qualify for vision analysis", len(select_creatives(report)))
        try:
            analysis = analyze_creatives(report)
        except ClaudeAnalyzerError as exc:
            log.warning("Claude analysis skipped: %s", exc)

    if analysis:
        print("=" * 72)
        print(analysis)
        print("=" * 72)

        # --- 5. Briefs out: Sheets tab 2 + design channel ------------------
        if not args.skip_sheets:
            try:
                sheets.append_briefs(analysis)
            except SheetsServiceError as exc:
                log.warning("Google Sheets brief append skipped: %s", exc)
        if not args.skip_slack:
            try:
                send_design_briefs(analysis)
            except SlackNotifierError as exc:
                log.warning("Slack design briefs skipped: %s", exc)

    log.info("Pipeline finished.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
