"""Writes extracted records and the processing log to a Google Sheet with gspread."""

from __future__ import annotations

import logging
import re
from typing import Any

import gspread
from gspread.exceptions import APIError, WorksheetNotFound

from .config import ConfigError
from .drive import DriveFile
from .schema import (
    COLUMN_WIDTHS,
    DEFAULT_COLUMN_WIDTH,
    FILE_ID_HEADER,
    LOG_COLUMNS,
    LOG_TAB,
    MONEY_COLUMNS,
    TAB_COLUMNS,
    TAB_NAMES,
    headers_for,
)

log = logging.getLogger(__name__)

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2})?)?$")
HEADER_COLOR = {"red": 0.91, "green": 0.94, "blue": 0.99}


class SheetsTransientError(Exception):
    """Rate limit or server error from Sheets. Retry on the next poll."""


class Formula(str):
    """A formula this program built itself, so it is written as-is."""


def hyperlink(url: str, label: str) -> Formula:
    def quote(text: str) -> str:
        return text.replace('"', '""')

    return Formula(f'=HYPERLINK("{quote(url)}","{quote(label)}")')


def to_cell(value: Any) -> Any:
    """Convert a value for a USER_ENTERED write.

    Dates and numbers are left for Sheets to type, so they sort and sum. Every other
    string gets a leading apostrophe, which forces plain text: a vendor name like
    "=IMPORTXML(...)" stays text instead of running, and "00123" keeps its zeros.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)) or isinstance(value, Formula):
        return value
    text = str(value)
    if ISO_DATE_RE.match(text):
        return text
    return "'" + text if text else ""


def _transient(exc: APIError) -> bool:
    status = getattr(getattr(exc, "response", None), "status_code", 0)
    return status in (429, 500, 502, 503, 504)


class SheetWriter:
    def __init__(self, spreadsheet: gspread.Spreadsheet) -> None:
        self.spreadsheet = spreadsheet
        self._worksheets: dict[str, gspread.Worksheet] = {}

    def ensure_tabs(self) -> None:
        """Create any missing tab with a bold, frozen header row. Safe to run repeatedly."""
        for doc_type in TAB_COLUMNS:
            self._worksheet(TAB_NAMES[doc_type], headers_for(doc_type))
        self._worksheet(LOG_TAB, LOG_COLUMNS)
        try:
            default = self.spreadsheet.worksheet("Sheet1")
            if not any(default.get_all_values()):
                self.spreadsheet.del_worksheet(default)
        except WorksheetNotFound:
            pass

    def _worksheet(self, title: str, headers: list[str]) -> gspread.Worksheet:
        if title in self._worksheets:
            return self._worksheets[title]
        try:
            ws = self.spreadsheet.worksheet(title)
            existing = ws.row_values(1)
            if not existing:
                self._set_up(ws, headers)  # an empty tab someone created by hand
            elif existing != headers:
                # Writing rows under different headers would put values in the wrong
                # columns, so stop instead.
                raise ConfigError(
                    f"The '{title}' tab has different columns than this version expects. "
                    f"Rename or delete the tab and run again to recreate it."
                )
        except WorksheetNotFound:
            log.info("Creating tab %r", title)
            ws = self.spreadsheet.add_worksheet(title=title, rows=1000, cols=len(headers))
            self._set_up(ws, headers)
        self._worksheets[title] = ws
        return ws

    def _set_up(self, ws: gspread.Worksheet, headers: list[str]) -> None:
        """Header row, frozen and shaded; column widths; two-decimal amounts. One API call."""
        ws.update([headers], "A1")
        sheet_id = ws.id
        requests: list[dict[str, Any]] = [
            {
                "repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1},
                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "backgroundColor": HEADER_COLOR}},
                    "fields": "userEnteredFormat(textFormat,backgroundColor)",
                }
            },
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
                    "fields": "gridProperties.frozenRowCount",
                }
            },
        ]
        for index, header in enumerate(headers):
            column = {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": index, "endIndex": index + 1}
            requests.append(
                {
                    "updateDimensionProperties": {
                        "range": column,
                        "properties": {"pixelSize": COLUMN_WIDTHS.get(header, DEFAULT_COLUMN_WIDTH)},
                        "fields": "pixelSize",
                    }
                }
            )
            if header in MONEY_COLUMNS:
                requests.append(
                    {
                        "repeatCell": {
                            "range": {"sheetId": sheet_id, "startRowIndex": 1,
                                      "startColumnIndex": index, "endColumnIndex": index + 1},
                            "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0.00"}}},
                            "fields": "userEnteredFormat.numberFormat",
                        }
                    }
                )
        self.spreadsheet.batch_update({"requests": requests})

    def _append(self, ws: gspread.Worksheet, row: list[Any]) -> None:
        try:
            ws.append_row([to_cell(v) for v in row], value_input_option="USER_ENTERED", table_range="A1")
        except APIError as exc:
            if _transient(exc):
                raise SheetsTransientError(str(exc)) from exc
            raise

    def has_record(self, doc_type: str, file_id: str) -> bool:
        """True if this file already has a row, e.g. from a run that crashed before moving it."""
        headers = headers_for(doc_type)
        ws = self._worksheet(TAB_NAMES[doc_type], headers)
        try:
            return file_id in ws.col_values(headers.index(FILE_ID_HEADER) + 1)
        except APIError as exc:
            if _transient(exc):
                raise SheetsTransientError(str(exc)) from exc
            raise

    def append_record(self, doc_type: str, record: dict[str, Any], file: DriveFile, processed_at: str) -> None:
        ws = self._worksheet(TAB_NAMES[doc_type], headers_for(doc_type))
        row = [hyperlink(file.link, file.name)]
        row += [record.get(field) for _, field in TAB_COLUMNS[doc_type]]
        row += [processed_at, file.id]
        self._append(ws, row)

    def append_log(
        self,
        timestamp: str,
        file: DriveFile,
        status: str,
        doc_type: str | None,
        reason: str,
        moved_to: str,
    ) -> None:
        ws = self._worksheet(LOG_TAB, LOG_COLUMNS)
        self._append(ws, [hyperlink(file.link, file.name), status, doc_type or "", reason, moved_to, timestamp, file.id])
