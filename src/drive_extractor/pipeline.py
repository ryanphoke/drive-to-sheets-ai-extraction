"""One polling pass: list the inbox, process each new file, move it on.

For each file the order is:
  1. decide the outcome (extract with Claude + validate, or reject early)
  2. write the result to the Sheet (data row and/or Log row)
  3. record the outcome in state
  4. move the file to "Processed" or "Needs review"
  5. mark it moved in state

A crash between any two steps is safe: data rows are skipped if the file ID is already
on the tab, and a file with a state entry is only moved, never re-extracted. With
QuickBooks turned on, invoices are posted as bills after the row is written; the
exporter checks for an existing bill first, so a retry never posts one twice.
Temporary errors (rate limits, network) leave the file in the inbox for the next poll;
after MAX_ATTEMPTS of them it goes to "Needs review".
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from googleapiclient.errors import HttpError

from .drive import DriveClient, DriveFile, DriveTransientError
from .extractor import ClaudeExtractor, FatalExtractionError, TransientExtractionError
from .notify import ReviewItem
from .quickbooks import BillExporter, QuickBooksExportError, QuickBooksSetupError, QuickBooksTransientError
from .sheets import SheetsTransientError, SheetWriter
from .state import StateEntry, StateStore
from .validation import validate_extraction

log = logging.getLogger(__name__)

PROCESSED = "processed"
NEEDS_REVIEW = "needs_review"
TRANSIENT_ERRORS = (DriveTransientError, SheetsTransientError, TransientExtractionError, QuickBooksTransientError)
FATAL_ERRORS = (FatalExtractionError, QuickBooksSetupError)  # every file would fail the same way


@dataclass
class Folders:
    inbox: str
    processed: str
    needs_review: str


@dataclass
class RunSummary:
    counts: Counter = field(default_factory=Counter)
    review_items: list[ReviewItem] = field(default_factory=list)  # files sent to Needs review this pass

    def __str__(self) -> str:
        if not self.counts:
            return "no new files"
        return ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(self.counts.items()))


@dataclass
class Outcome:
    status: str
    reason: str
    doc_type: str | None = None


class Pipeline:
    def __init__(
        self,
        drive: DriveClient,
        sheets: SheetWriter,
        extractor: ClaudeExtractor,
        state: StateStore,
        folders: Folders,
        max_attempts: int = 3,
        clock: Callable[[], datetime] = datetime.now,
        max_files_per_run: int = 0,
        accounting: BillExporter | None = None,
    ) -> None:
        self.accounting = accounting  # optional: post invoices to QuickBooks as bills
        self.drive = drive
        self.sheets = sheets
        self.extractor = extractor
        self.state = state
        self.folders = folders
        self.max_attempts = max_attempts
        self.clock = clock
        self.max_files_per_run = max_files_per_run  # 0 = no limit
        self._attempts: Counter = Counter()  # transient failures per file ID, this process only
        self._review_items: list[ReviewItem] = []

    def _now(self) -> str:
        return self.clock().strftime("%Y-%m-%d %H:%M:%S")

    def _folder_name(self, folder_id: str) -> str:
        return {self.folders.processed: "Processed", self.folders.needs_review: "Needs review"}.get(folder_id, folder_id)

    def run_once(self) -> RunSummary:
        summary = RunSummary()
        self._review_items = []
        files = self.drive.list_files(self.folders.inbox)
        if files:
            log.info("Found %d file(s) in the inbox", len(files))
        if self.max_files_per_run and len(files) > self.max_files_per_run:
            # Keeps a scheduled run short enough to finish before the next one starts.
            log.info("Processing the oldest %d now; the rest on the next poll", self.max_files_per_run)
            files = files[: self.max_files_per_run]
        for file in files:
            try:
                result = self.process_file(file)
            except TRANSIENT_ERRORS as exc:
                result = self._handle_transient(file, exc)
            except FATAL_ERRORS:
                raise  # bad credentials or settings: every file would fail the same way
            except Exception:
                # Unexpected (e.g. the service account can't move this file). Log it and
                # carry on with the other files; this one is retried on the next poll.
                log.exception("%s: unexpected error", file.name)
                result = "error"
            summary.counts[result] += 1
        summary.review_items = list(self._review_items)
        return summary

    def _handle_transient(self, file: DriveFile, exc: Exception) -> str:
        self._attempts[file.id] += 1
        attempt = self._attempts[file.id]
        if attempt < self.max_attempts:
            log.warning("%s: temporary error, will retry next poll (attempt %d/%d): %s",
                        file.name, attempt, self.max_attempts, exc)
            return "retry_later"
        log.error("%s: giving up after %d attempts: %s", file.name, attempt, exc)
        try:
            self._finish(file, Outcome(NEEDS_REVIEW, f"Failed after {attempt} attempts: {exc}"))
        except TRANSIENT_ERRORS as again:
            log.error("%s: could not record the failure either, will retry next poll: %s", file.name, again)
            return "retry_later"
        return NEEDS_REVIEW

    def process_file(self, file: DriveFile) -> str:
        existing = self.state.get(file.id)
        if existing:
            return self._resume(file, existing)

        outcome = self._decide(file)
        self._finish(file, outcome)
        self._attempts.pop(file.id, None)
        return outcome.status

    def _resume(self, file: DriveFile, entry: StateEntry) -> str:
        """A file we already handled is still (or again) in the inbox: just move it."""
        if entry.moved:
            log.warning("%s was already processed on %s; moving it back to %s. "
                        "Delete its row from the _state tab to process it again.",
                        file.name, entry.recorded_at, self._folder_name(entry.destination))
        else:
            log.info("%s: outcome already recorded, finishing the move", file.name)
        self._move(file, entry.destination)
        return "already_processed"

    def _decide(self, file: DriveFile) -> Outcome:
        if not file.is_pdf:
            return Outcome(NEEDS_REVIEW, f"Not a PDF ({file.mime_type})")

        duplicate = self.state.find_by_md5(file.md5) if file.md5 else None
        if duplicate:
            return Outcome(NEEDS_REVIEW, f"Duplicate of {duplicate.file_name}, processed {duplicate.recorded_at}")

        log.info("%s: downloading", file.name)
        try:
            pdf = self.drive.download(file.id)
        except HttpError as exc:
            return Outcome(NEEDS_REVIEW, f"Could not download the file: {getattr(exc, 'reason', exc)}")

        log.info("%s: extracting with %s", file.name, self.extractor.model)
        extraction = self.extractor.extract(pdf, file.name)
        if not extraction.ok:
            return Outcome(NEEDS_REVIEW, extraction.error or "Extraction failed")
        log.info("%s: %s tokens in, %s out", file.name, extraction.input_tokens, extraction.output_tokens)

        validation = validate_extraction(extraction.data or {})
        if not validation.ok:
            return Outcome(NEEDS_REVIEW, validation.reason(), validation.doc_type)

        record = validation.record
        if validation.doc_type == "invoice":
            same = self.sheets.find_invoice(record.get("vendor_name"), record.get("invoice_number"), file.id)
            if same:
                return Outcome(NEEDS_REVIEW, f"Same vendor and invoice number as {same}, already on the Invoices tab",
                               validation.doc_type)

        if not self.sheets.has_record(validation.doc_type, file.id):
            self.sheets.append_record(validation.doc_type, record, file, self._now())
        reason = "OK" + (f" (warnings: {'; '.join(validation.warnings)})" if validation.warnings else "")

        if self.accounting and validation.doc_type == "invoice":
            # The row is already on the Sheet, so a retry after a temporary error only
            # re-tries this step, and the exporter never posts the same invoice twice.
            try:
                reason += "; " + self.accounting.export_invoice(record, file.name, file.link, pdf=pdf)
            except QuickBooksExportError as exc:
                return Outcome(NEEDS_REVIEW, f"On the Invoices tab, but not sent to {self.accounting.name}: {exc}",
                               validation.doc_type)
        return Outcome(PROCESSED, reason, validation.doc_type)

    def _finish(self, file: DriveFile, outcome: Outcome) -> None:
        destination = self.folders.processed if outcome.status == PROCESSED else self.folders.needs_review
        now = self._now()
        self.sheets.append_log(now, file, outcome.status, outcome.doc_type, outcome.reason,
                               self._folder_name(destination))
        self.state.record(StateEntry(file.id, file.name, file.md5 or "", outcome.status, destination, now))

        if outcome.status == PROCESSED:
            log.info("%s: processed as %s -> Processed", file.name, outcome.doc_type)
        else:
            log.warning("%s: needs review -> %s", file.name, outcome.reason)
            self._review_items.append(ReviewItem(file.name, file.link, outcome.reason))
        self._move(file, destination)

    def _move(self, file: DriveFile, destination: str) -> None:
        self.drive.move(file.id, destination)
        self.state.mark_moved(file.id)
