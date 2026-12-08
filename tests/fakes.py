"""In-memory stand-ins for Google Drive, a gspread Spreadsheet, and Claude."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

from gspread.exceptions import WorksheetNotFound

from drive_extractor.drive import DriveFile
from drive_extractor.extractor import ExtractionResult

from expected_extractions import EXTRACTIONS


# --------------------------------------------------------------------------- Drive

@dataclass
class _StoredFile:
    meta: DriveFile
    folder: str
    content: bytes


class FakeDrive:
    def __init__(self) -> None:
        self.files: dict[str, _StoredFile] = {}
        self.folders: dict[str, str] = {"inbox": "Inbox"}  # id -> name
        self.fail_next_moves = 0
        self.move_error: Callable[[], Exception] | None = None
        self.download_calls = Counter()
        self._next = 0

    def add(self, name: str, content: bytes, folder: str = "inbox", mime: str | None = None,
            file_id: str | None = None) -> DriveFile:
        self._next += 1
        file_id = file_id or f"file{self._next:03d}"
        mime = mime or ("application/pdf" if name.endswith(".pdf") else "text/plain")
        meta = DriveFile(id=file_id, name=name, mime_type=mime, size=len(content),
                         md5=hashlib.md5(content).hexdigest(), created_time=f"2026-12-08T10:{self._next:02d}:00Z")
        self.files[file_id] = _StoredFile(meta, folder, content)
        return meta

    def in_folder(self, folder: str) -> list[str]:
        return sorted(f.meta.name for f in self.files.values() if f.folder == folder)

    # --- DriveClient interface
    def get_folder(self, folder_id: str) -> dict:
        return {"id": folder_id, "name": self.folders[folder_id], "mimeType": "application/vnd.google-apps.folder"}

    def list_files(self, folder_id: str) -> list[DriveFile]:
        return [f.meta for f in self.files.values() if f.folder == folder_id]

    def download(self, file_id: str) -> bytes:
        self.download_calls[file_id] += 1
        return self.files[file_id].content

    def move(self, file_id: str, to_folder_id: str) -> None:
        if self.fail_next_moves:
            self.fail_next_moves -= 1
            raise (self.move_error() if self.move_error else RuntimeError("simulated move failure"))
        self.files[file_id].folder = to_folder_id

    def find_or_create_folder(self, name: str, parent_id: str) -> str:
        for folder_id, folder_name in self.folders.items():
            if folder_name == name:
                return folder_id
        folder_id = name.lower().replace(" ", "_")
        self.folders[folder_id] = name
        return folder_id


# --------------------------------------------------------------------------- gspread

class FakeWorksheet:
    _ids = 0

    def __init__(self, title: str) -> None:
        FakeWorksheet._ids += 1
        self.id = FakeWorksheet._ids
        self.title = title
        self.rows: list[list[Any]] = []
        self.hidden = False
        self.frozen_rows = 0
        self.append_calls: list[dict[str, Any]] = []

    def update(self, values: list[list[Any]], range_name: str = "A1") -> None:
        start = int(re.sub(r"[A-Z]", "", range_name) or 1)
        for offset, row in enumerate(values):
            index = start - 1 + offset
            while len(self.rows) <= index:
                self.rows.append([])
            self.rows[index] = list(row)

    def format(self, *_args, **_kwargs) -> None:
        pass

    def freeze(self, rows: int = 0, **_kwargs) -> None:
        self.frozen_rows = rows

    def hide(self) -> None:
        self.hidden = True

    def append_row(self, values: list[Any], value_input_option: str = "RAW", table_range: str | None = None) -> dict:
        self.append_calls.append({"values": list(values), "value_input_option": value_input_option})
        if value_input_option == "USER_ENTERED":
            # Like Sheets: a leading apostrophe only forces text and is not part of the value.
            values = [v[1:] if isinstance(v, str) and v.startswith("'") else v for v in values]
        self.rows.append(list(values))
        n = len(self.rows)
        return {"updates": {"updatedRange": f"{self.title}!A{n}:G{n}"}}

    def row_values(self, row: int) -> list[Any]:
        return list(self.rows[row - 1]) if len(self.rows) >= row else []

    def col_values(self, col: int) -> list[Any]:
        return [row[col - 1] if len(row) >= col else "" for row in self.rows]

    def get_all_values(self) -> list[list[str]]:
        return [[str(v) for v in row] for row in self.rows]

    def find(self, query: str, in_column: int | None = None):
        for i, row in enumerate(self.rows, start=1):
            if in_column and len(row) >= in_column and row[in_column - 1] == query:
                return type("Cell", (), {"row": i})()
        return None

    def update_cell(self, row: int, col: int, value: Any) -> None:
        while len(self.rows[row - 1]) < col:
            self.rows[row - 1].append("")
        self.rows[row - 1][col - 1] = value

    def header(self) -> list[Any]:
        return self.rows[0]

    def records(self) -> list[dict[str, Any]]:
        return [dict(zip(self.rows[0], row)) for row in self.rows[1:]]


class FakeSpreadsheet:
    def __init__(self) -> None:
        self.title = "Document Intake"
        self.sheets: dict[str, FakeWorksheet] = {"Sheet1": FakeWorksheet("Sheet1")}

    def worksheet(self, title: str) -> FakeWorksheet:
        if title not in self.sheets:
            raise WorksheetNotFound(title)
        return self.sheets[title]

    def add_worksheet(self, title: str, rows: int = 1000, cols: int = 26) -> FakeWorksheet:
        self.sheets[title] = FakeWorksheet(title)
        return self.sheets[title]

    def del_worksheet(self, ws: FakeWorksheet) -> None:
        del self.sheets[ws.title]

    def batch_update(self, body: dict[str, Any]) -> dict:
        """Records formatting requests and applies the frozen-row setting."""
        for request in body["requests"]:
            props = request.get("updateSheetProperties", {}).get("properties")
            if props:
                ws = next(w for w in self.sheets.values() if w.id == props["sheetId"])
                ws.frozen_rows = props["gridProperties"]["frozenRowCount"]
        self.batch_requests = getattr(self, "batch_requests", []) + body["requests"]
        return {}


# --------------------------------------------------------------------------- Claude

@dataclass
class FakeExtractor:
    model: str = "fake-claude"
    responses: dict[str, dict[str, Any]] = field(default_factory=lambda: dict(EXTRACTIONS))
    errors: dict[str, list[Exception]] = field(default_factory=dict)  # name -> exceptions to raise, in order
    calls: Counter = field(default_factory=Counter)

    def extract(self, pdf_bytes: bytes, filename: str) -> ExtractionResult:
        self.calls[filename] += 1
        queued = self.errors.get(filename)
        if queued:
            raise queued.pop(0)
        return ExtractionResult(data=self.responses[filename], model=self.model, input_tokens=1500, output_tokens=300)
