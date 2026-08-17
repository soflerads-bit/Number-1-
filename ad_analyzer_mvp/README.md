# Ad Analyzer MVP

Merges Meta Ads spend with Hyros book-event attribution, classifies every
creative with traffic-light rules, sends the winners and losers to Claude for
visual analysis, and pushes the result to Google Sheets and Slack.

## Layout

```
ad_analyzer_mvp/
├── main.py              # entry point / execution pipeline
├── config.py            # constants & threshold settings
├── data_processor.py    # data matching & metrics calculation
├── claude_analyzer.py   # Anthropic Vision API integration
├── sheets_service.py    # Google Sheets read/write
├── slack_notifier.py    # Slack webhook triggers
├── .env.example
├── requirements.txt
└── data/                # mock CSVs for the MVP
    ├── meta_ads_sample.csv
    └── hyros_book_events_sample.csv
```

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

## Notes

* `CLAUDE_MODEL` in `.env` selects the vision model — any vision-capable
  Claude model works.
* Video creatives cannot be sent to the Messages API as image blocks. They are
  passed to the model as a text reference; extracting a representative frame
  first is the natural next step.
* Only the SCALE and KILL creatives are sent to Claude — that is the contrast
  the analysis needs, and it keeps the call small.
