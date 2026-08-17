"""Google Sheets read/write: the statuses tab and the AI briefs tab."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

import config
from data_processor import to_sheet_rows

log = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]


class SheetsServiceError(RuntimeError):
    """Raised when the spreadsheet could not be reached or written to."""


class SheetsService:
    """Thin wrapper over gspread for the two tabs this pipeline owns."""

    def __init__(self, credentials: str | None = None, sheet_id: str | None = None):
        self.credentials = credentials if credentials is not None else config.GOOGLE_SHEETS_CREDENTIALS
        self.sheet_id = sheet_id if sheet_id is not None else config.GOOGLE_SHEET_ID
        self._spreadsheet = None

    # -- connection ---------------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self.credentials and self.sheet_id)

    def _load_credentials(self):
        from google.oauth2.service_account import Credentials

        raw = self.credentials.strip()
        if raw.startswith("{"):
            info = json.loads(raw)
        else:
            path = Path(raw).expanduser()
            if not path.is_absolute():
                path = (config.BASE_DIR / path).resolve()
            if not path.exists():
                raise SheetsServiceError(f"service account file not found: {path}")
            info = json.loads(path.read_text())
        return Credentials.from_service_account_info(info, scopes=SCOPES)

    def connect(self):
        """Open the spreadsheet, reusing the handle on later calls."""
        if self._spreadsheet is not None:
            return self._spreadsheet
        if not self.configured:
            raise SheetsServiceError(
                "GOOGLE_SHEETS_CREDENTIALS and GOOGLE_SHEET_ID must both be set"
            )

        try:
            import gspread
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise SheetsServiceError(
                "gspread is not installed — run `pip install -r requirements.txt`"
            ) from exc

        client = gspread.authorize(self._load_credentials())
        try:
            if self.sheet_id.startswith("http"):
                self._spreadsheet = client.open_by_url(self.sheet_id)
            else:
                self._spreadsheet = client.open_by_key(self.sheet_id)
        except Exception as exc:  # gspread raises a family of API errors
            raise SheetsServiceError(f"could not open spreadsheet: {exc}") from exc

        log.info("Connected to spreadsheet %r", self._spreadsheet.title)
        return self._spreadsheet

    def _worksheet(self, title: str, rows: int = 200, cols: int = 12):
        import gspread

        spreadsheet = self.connect()
        try:
            return spreadsheet.worksheet(title)
        except gspread.WorksheetNotFound:
            log.info("Creating worksheet %r", title)
            return spreadsheet.add_worksheet(title=title, rows=rows, cols=cols)

    # -- writes -------------------------------------------------------------
    def write_statuses(self, df: pd.DataFrame, tab: str | None = None) -> int:
        """Overwrite Tab 1 with the consolidated table. Returns rows written."""
        rows = to_sheet_rows(df)
        worksheet = self._worksheet(
            tab or config.SHEET_TAB_RAW, rows=max(len(rows) + 20, 100)
        )
        worksheet.clear()
        worksheet.update(values=rows, range_name="A1")
        worksheet.format("A1:F1", {"textFormat": {"bold": True}})
        log.info("Wrote %d ad rows to %r", len(rows) - 1, worksheet.title)
        return len(rows) - 1

    def append_briefs(self, analysis: str, tab: str | None = None) -> None:
        """Append a timestamped block of AI creative insights to Tab 2."""
        worksheet = self._worksheet(tab or config.SHEET_TAB_BRIEFS, cols=2)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        rows = [[stamp, "AI creative analysis"]]
        rows.extend([["", line] for line in analysis.splitlines()])
        rows.append(["", ""])

        if not worksheet.get_all_values():
            rows.insert(0, ["Generated at", "Insight"])

        worksheet.append_rows(rows, value_input_option="RAW")
        log.info("Appended %d brief lines to %r", len(rows), worksheet.title)
