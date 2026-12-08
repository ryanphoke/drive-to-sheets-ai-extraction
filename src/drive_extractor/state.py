"""Remembers which Drive files were handled, so none is processed twice.

Each file gets an entry as soon as its outcome is decided (row written, or sent to
review) and is marked "moved" once it has left the inbox. If the move fails, the next
poll finds the entry and only retries the move; it never calls Claude again.

Two backends with the same interface:
- SheetState: a hidden "_state" tab in the output spreadsheet (default; nothing to
  keep on the server, survives redeploys).
- JsonFileState: a local JSON file (handy for local runs and tests).
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from gspread.exceptions import WorksheetNotFound

from .schema import STATE_COLUMNS, STATE_TAB


@dataclass
class StateEntry:
    file_id: str
    file_name: str
    md5: str
    outcome: str  # "processed" or "needs_review"
    destination: str  # Drive folder ID the file belongs in
    recorded_at: str
    moved: bool = False


class StateStore(Protocol):
    def get(self, file_id: str) -> StateEntry | None: ...
    def find_by_md5(self, md5: str) -> StateEntry | None: ...
    def record(self, entry: StateEntry) -> None: ...
    def mark_moved(self, file_id: str) -> None: ...


class JsonFileState:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._entries: dict[str, StateEntry] = {}
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
            self._entries = {k: StateEntry(**v) for k, v in raw.items()}

    def get(self, file_id: str) -> StateEntry | None:
        return self._entries.get(file_id)

    def find_by_md5(self, md5: str) -> StateEntry | None:
        return next((e for e in self._entries.values() if md5 and e.md5 == md5 and e.outcome == "processed"), None)

    def record(self, entry: StateEntry) -> None:
        self._entries[entry.file_id] = entry
        self._save()

    def mark_moved(self, file_id: str) -> None:
        self._entries[file_id].moved = True
        self._save()

    def _save(self) -> None:
        # Write to a temp file and rename, so a crash never leaves a half-written file.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {k: asdict(v) for k, v in self._entries.items()}
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, self.path)


class SheetState:
    def __init__(self, spreadsheet) -> None:
        try:
            self.ws = spreadsheet.worksheet(STATE_TAB)
        except WorksheetNotFound:
            self.ws = spreadsheet.add_worksheet(title=STATE_TAB, rows=1000, cols=len(STATE_COLUMNS))
            self.ws.update([STATE_COLUMNS], "A1")
            self.ws.hide()
        self._entries: dict[str, StateEntry] = {}
        self._rows: dict[str, int] = {}
        for row_number, row in enumerate(self.ws.get_all_values()[1:], start=2):
            if not row or not row[0]:
                continue
            row = (row + [""] * len(STATE_COLUMNS))[: len(STATE_COLUMNS)]
            self._entries[row[0]] = StateEntry(
                file_id=row[0],
                file_name=row[1],
                md5=row[2],
                outcome=row[3],
                destination=row[4],
                recorded_at=row[5],
                moved=row[6].upper() == "TRUE",
            )
            self._rows[row[0]] = row_number

    def get(self, file_id: str) -> StateEntry | None:
        return self._entries.get(file_id)

    def find_by_md5(self, md5: str) -> StateEntry | None:
        return next((e for e in self._entries.values() if md5 and e.md5 == md5 and e.outcome == "processed"), None)

    def record(self, entry: StateEntry) -> None:
        values = [entry.file_id, entry.file_name, entry.md5, entry.outcome, entry.destination, entry.recorded_at,
                  "TRUE" if entry.moved else "FALSE"]
        response = self.ws.append_row(values, value_input_option="RAW", table_range="A1")
        self._entries[entry.file_id] = entry
        updated = (response or {}).get("updates", {}).get("updatedRange", "")
        # updatedRange looks like "_state!A12:G12"
        try:
            self._rows[entry.file_id] = int(updated.split("!")[1].split(":")[0].lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
        except (IndexError, ValueError):
            cell = self.ws.find(entry.file_id, in_column=1)
            self._rows[entry.file_id] = cell.row if cell else 0

    def mark_moved(self, file_id: str) -> None:
        self._entries[file_id].moved = True
        row = self._rows.get(file_id)
        if row:
            self.ws.update_cell(row, STATE_COLUMNS.index("moved") + 1, "TRUE")
