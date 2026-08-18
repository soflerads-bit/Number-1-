# Ad Analyzer MVP

Merges Meta Ads spend with Hyros book-event attribution, classifies every
creative with traffic-light rules, sends the winners and losers to Claude for
visual analysis, and pushes the result to Google Sheets and Slack.

## Layout

```
ad_analyzer_mvp/
├── main.py              # entry point / execution pipeline
├── config.py            # constants & threshold settings
├── hyros_client.py      # Hyros REST API (primary data source)
├── data_processor.py    # data matching & metrics calculation
├── claude_analyzer.py   # Anthropic Vision API integration
├── sheets_service.py    # Google Sheets read/write
├── slack_notifier.py    # Slack webhook triggers
├── .env.example
├── requirements.txt
├── data/                # mock CSVs (fallback source)
│   ├── meta_ads_sample.csv
│   └── hyros_book_events_sample.csv
└── tests/
    ├── test_hyros_client.py
    └── fixtures/hyros_ad_report.json   # recorded live Hyros response
```

## Where the data comes from

Hyros already joins ad-platform spend with its own attribution, so **one**
ad-level attribution report supplies almost the whole table — spend, CTR,
clicks, leads, book events and revenue, per ad. There is no Meta/Hyros join to
do when using the API source; `merge_data` is only needed for the CSV path.

```bash
python main.py --check-hyros    # confirm key, base URL and header
python main.py                  # live, trailing 30 days
python main.py --days 7
python main.py --start 2026-01-01 --end 2026-08-17
python main.py --source csv     # fall back to the mock CSVs
```

**Confirm the transport settings before the first run.** `HYROS_API_BASE_URL`,
`HYROS_AUTH_HEADER` and `HYROS_REPORT_PATH` in `.env` could not be verified
against the official API reference from the build environment (all Hyros docs
domains were blocked by network egress policy). The request contract and
response field names *were* verified against live responses. `--check-hyros`
tells you which is wrong: a 404 means the URL or path, a 401 means the header
or key.

### Window and timezone

The Hyros account reports in its own timezone (`HYROS_ACCOUNT_UTC_OFFSET_HOURS`,
−10:00 for Sophie Society) and **rejects future dates**. The default window
therefore ends *yesterday* in account time, not today. Every report states the
window it covers:

```
Window 2026-07-18 .. 2026-08-16 (account tz UTC-10) · LAST_CLICK attribution · book events = CALLS
```

### What counts as a book event

`BOOK_EVENT_FIELD` selects the Hyros metric: `CALLS` (default), `UNIQUE_CALLS`
or `QUALIFIED_CALLS`. This changes every CPB number in the report, so it is
stated in the output rather than left implicit.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then fill in the keys you have
```

## Verifying the matching logic (no credentials needed)

```bash
python main.py --dry-run
```

This loads both CSVs, joins on Ad ID, computes CPL / CPB / book rate, assigns
statuses and prints the table — nothing is sent anywhere.

## Full run

```bash
python main.py                    # everything
python main.py --skip-vision      # statuses to Sheets + Slack, no Claude call
python main.py --target-cpb 120   # override the threshold for one run
python main.py --out report.csv   # also dump the full report locally
```

Each integration degrades on its own: a missing `ANTHROPIC_API_KEY`,
spreadsheet id or webhook logs a warning and the rest of the pipeline
continues.

## Metrics

| Metric | Formula |
| --- | --- |
| CPL | `Spend / Meta Leads` |
| Cost per Book (CPB) | `Spend / Hyros Book Events` |
| Book Rate | `Hyros Book Events / Meta Leads × 100%` |
| ROAS | `Revenue / Spend` |

CPL and CPB are blank rather than infinite when the denominator is zero —
"no books yet" is not the same statement as "infinitely expensive book".

## Traffic-light rules

Evaluated in priority order, so a creative carries exactly one status.

| Status | Rule |
| --- | --- |
| 🔴 KILL | `Spend > 2 × TARGET_CPB` with 0 book events, **or** the ad books but at `CPB > 1.5 × TARGET_CPB` |
| 🟢 SCALE | `CPB ≤ TARGET_CPB` and `book events ≥ 2` |
| 🟡 ITERATE | CTR in the top 20% but 0 book events — the hook lands, the offer does not |
| ⚪ MONITOR | anything else |

The cost half of the KILL rule only applies to ads that *have* booked. A
zero-book ad has an undefined CPB, so it is judged on spend alone — which
keeps a cheap, high-CTR ad in ITERATE instead of killing it before it has had
a fair test.

## Data matching

The join is strictly on Ad ID (the value Hyros parses out of the UTM
parameters), as a left join from Meta:

* An ad with Meta spend and no Hyros row genuinely has zero book events —
  dropping it would hide exactly the spend worth killing.
* Hyros ad ids with no Meta spend are logged and ignored; no metric can be
  computed without spend.
* Repeated ad ids on either side are aggregated first (spend and leads summed,
  CTR re-weighted by spend), so day-level exports work unchanged.

## Calibrating TARGET_CPB

The default is **450**, chosen because the live Sophie Society account
(`443708703228357`) ran at **$453.93 per booked call** across YTD 2026
($945,081.64 spend / 2,082 calls / 11,236 leads / 18.53% book rate).

That is the *observed average*, not a target — set it from your own unit
economics. Setting it at the average means roughly half the account is failing
the bar by construction; setting it far below (the original placeholder was
100) turns every ad red.

## Notes

* `CLAUDE_MODEL` in `.env` selects the vision model — any vision-capable
  Claude model works.
* Hyros carries no creative asset, so `media_url` is empty on the API path
  and the vision step has nothing to look at until Meta is connected.
* Video creatives cannot be sent to the Messages API as image blocks. They are
  passed to the model as a text reference; extracting a representative frame
  first is the natural next step.
* Only the SCALE and KILL creatives are sent to Claude — that is the contrast
  the analysis needs, and it keeps the call small.
