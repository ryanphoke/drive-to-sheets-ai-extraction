"""End to end over the sample documents, with Drive, Sheets and Claude faked."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from drive_extractor.extractor import FatalExtractionError, TransientExtractionError
from drive_extractor.pipeline import Folders, Pipeline
from drive_extractor.sheets import SheetWriter
from drive_extractor.state import JsonFileState, SheetState
from expected_extractions import EXPECTED_OUTCOMES
from fakes import FakeDrive, FakeExtractor, FakeSpreadsheet

FOLDERS = Folders(inbox="inbox", processed="processed", needs_review="needs_review")


@pytest.fixture
def env(samples_dir):
    drive = FakeDrive()
    drive.folders.update({"processed": "Processed", "needs_review": "Needs review"})
    for name in EXPECTED_OUTCOMES:
        drive.add(name, (samples_dir / name).read_bytes())
    spreadsheet = FakeSpreadsheet()
    sheets = SheetWriter(spreadsheet)
    sheets.ensure_tabs()
    extractor = FakeExtractor()
    state = SheetState(spreadsheet)
    pipeline = Pipeline(drive, sheets, extractor, state, FOLDERS, max_attempts=3,
                        clock=lambda: datetime(2026, 12, 8, 9, 30))
    return pipeline, drive, spreadsheet, extractor


def test_sorts_samples_into_processed_and_needs_review(env):
    pipeline, drive, spreadsheet, _ = env

    summary = pipeline.run_once()

    assert summary.counts == {"processed": 6, "needs_review": 4}
    assert drive.in_folder("inbox") == []
    expected_processed = sorted(n for n, (s, _) in EXPECTED_OUTCOMES.items() if s == "processed")
    expected_review = sorted(n for n, (s, _) in EXPECTED_OUTCOMES.items() if s == "needs_review")
    assert drive.in_folder("processed") == expected_processed
    assert drive.in_folder("needs_review") == expected_review


def test_writes_one_row_per_document_to_the_right_tab(env):
    pipeline, _, spreadsheet, _ = env
    pipeline.run_once()

    invoices = spreadsheet.worksheet("Invoices").records()
    intake = spreadsheet.worksheet("Intake Forms").records()
    letters = spreadsheet.worksheet("Letters").records()
    assert len(invoices) == 2 and len(intake) == 2 and len(letters) == 2

    northwind = next(r for r in invoices if r["Invoice #"] == "INV-20417")
    assert northwind["Total"] == 866.97
    assert northwind["Invoice Date"] == "2026-11-03"
    assert northwind["Line Items"] == 3
    assert northwind["Source File"].startswith('=HYPERLINK("https://drive.google.com/file/d/')

    lopez = next(r for r in intake if r["Full Name"] == "Maria Elena Lopez")
    assert lopez["Date of Birth"] == "1986-03-14"
    assert lopez["Household Size"] == 4
    assert lopez["Consent Signed"] == "Yes"

    assert {r["Action Deadline"] for r in letters} == {"2027-01-15", "2027-01-31"}


def test_logs_every_file_with_the_reason(env):
    pipeline, _, spreadsheet, _ = env
    pipeline.run_once()

    log_rows = spreadsheet.worksheet("Log").records()
    assert len(log_rows) == len(EXPECTED_OUTCOMES)
    by_id = {row["Drive File ID"]: row for row in log_rows}
    for meta in (f.meta for f in pipeline.drive.files.values()):
        status, phrase = EXPECTED_OUTCOMES[meta.name]
        row = by_id[meta.id]
        assert row["Status"] == status
        if phrase:
            assert phrase in row["Reason"], (meta.name, row["Reason"])
        assert row["Moved To"] == ("Processed" if status == "processed" else "Needs review")


def test_state_tab_is_hidden_and_lists_every_file(env):
    pipeline, _, spreadsheet, _ = env
    pipeline.run_once()

    state_ws = spreadsheet.worksheet("_state")
    assert state_ws.hidden
    rows = state_ws.records()
    assert len(rows) == len(EXPECTED_OUTCOMES)
    assert all(r["moved"] == "TRUE" for r in rows)


def test_second_run_does_nothing(env):
    pipeline, _, spreadsheet, extractor = env
    pipeline.run_once()
    calls_after_first = sum(extractor.calls.values())

    assert str(pipeline.run_once()) == "no new files"
    assert sum(extractor.calls.values()) == calls_after_first


def test_file_put_back_in_inbox_is_not_processed_again(env):
    pipeline, drive, spreadsheet, extractor = env
    pipeline.run_once()
    lopez = next(f for f in drive.files.values() if f.meta.name == "intake_form_maria_lopez.pdf")
    lopez.folder = "inbox"

    summary = pipeline.run_once()

    assert summary.counts == {"already_processed": 1}
    assert extractor.calls["intake_form_maria_lopez.pdf"] == 1
    assert lopez.folder == "processed"
    assert len(spreadsheet.worksheet("Intake Forms").records()) == 2


def test_failed_move_is_retried_without_calling_claude_again(env):
    pipeline, drive, spreadsheet, extractor = env
    for f in list(drive.files):
        if drive.files[f].meta.name != "invoice_northwind_office_supply_INV-20417.pdf":
            del drive.files[f]
    drive.fail_next_moves = 1

    first = pipeline.run_once()
    assert first.counts == {"error": 1}
    assert drive.in_folder("inbox") == ["invoice_northwind_office_supply_INV-20417.pdf"]

    second = pipeline.run_once()
    assert second.counts == {"already_processed": 1}
    assert drive.in_folder("processed") == ["invoice_northwind_office_supply_INV-20417.pdf"]
    assert extractor.calls["invoice_northwind_office_supply_INV-20417.pdf"] == 1
    assert len(spreadsheet.worksheet("Invoices").records()) == 1


def test_row_is_not_duplicated_if_state_was_lost(env, tmp_path):
    """Crash after the row was written but before state was saved: no second row."""
    pipeline, drive, spreadsheet, extractor = env
    pipeline.run_once()
    northwind = next(f for f in drive.files.values() if f.meta.name.startswith("invoice_northwind"))
    northwind.folder = "inbox"
    pipeline.state = JsonFileState(tmp_path / "empty-state.json")

    pipeline.run_once()

    assert len(spreadsheet.worksheet("Invoices").records()) == 2  # still just Northwind + Greenleaf


def test_temporary_errors_retry_then_give_up(env):
    pipeline, drive, _, extractor = env
    name = "letter_oakridge_lease_renewal.pdf"
    extractor.errors[name] = [TransientExtractionError("rate limited")] * 3

    first = pipeline.run_once()
    assert first.counts["retry_later"] == 1
    assert name in drive.in_folder("inbox")

    pipeline.run_once()
    assert name in drive.in_folder("inbox")

    third = pipeline.run_once()
    assert third.counts == {"needs_review": 1}
    assert name in drive.in_folder("needs_review")


def test_temporary_error_then_success(env):
    pipeline, drive, _, extractor = env
    name = "letter_oakridge_lease_renewal.pdf"
    extractor.errors[name] = [TransientExtractionError("overloaded")]

    pipeline.run_once()
    pipeline.run_once()

    assert name in drive.in_folder("processed")


def test_duplicate_upload_goes_to_review(env, samples_dir):
    pipeline, drive, spreadsheet, _ = env
    pipeline.run_once()
    copy = drive.add("Copy of invoice_northwind.pdf",
                     (samples_dir / "invoice_northwind_office_supply_INV-20417.pdf").read_bytes())

    pipeline.run_once()

    assert drive.files[copy.id].folder == "needs_review"
    reason = spreadsheet.worksheet("Log").records()[-1]["Reason"]
    assert "Duplicate of invoice_northwind_office_supply_INV-20417.pdf" in reason
    assert len(spreadsheet.worksheet("Invoices").records()) == 2


def test_same_invoice_as_a_different_file_goes_to_review(env):
    """A re-scan or re-export has different bytes, so the checksum misses it; vendor + number don't."""
    pipeline, drive, spreadsheet, extractor = env
    pipeline.run_once()
    rescan = drive.add("scan_0042.pdf", b"%PDF-1.7 a different scan of the same paper invoice")
    same = json.loads(json.dumps(extractor.responses["invoice_northwind_office_supply_INV-20417.pdf"]))
    same["invoice"]["vendor_name"] = "NORTHWIND OFFICE SUPPLY"
    same["invoice"]["invoice_number"] = "inv 20417"
    extractor.responses["scan_0042.pdf"] = same

    pipeline.run_once()

    assert drive.files[rescan.id].folder == "needs_review"
    reason = spreadsheet.worksheet("Log").records()[-1]["Reason"]
    assert reason == ("Same vendor and invoice number as invoice_northwind_office_supply_INV-20417.pdf, "
                      "already on the Invoices tab")
    assert len(spreadsheet.worksheet("Invoices").records()) == 2


def test_same_invoice_number_from_another_vendor_is_not_a_duplicate(env):
    pipeline, drive, spreadsheet, extractor = env
    pipeline.run_once()
    other = drive.add("other_vendor.pdf", b"%PDF-1.7 another vendor")
    data = json.loads(json.dumps(extractor.responses["invoice_greenleaf_catering_GL-1182.pdf"]))
    data["invoice"]["invoice_number"] = "INV-20417"
    extractor.responses["other_vendor.pdf"] = data

    pipeline.run_once()

    assert drive.files[other.id].folder == "processed"
    assert len(spreadsheet.worksheet("Invoices").records()) == 3


def test_bad_credentials_stop_the_run_and_leave_files(env):
    pipeline, drive, _, extractor = env
    first = sorted(drive.files.values(), key=lambda f: f.meta.created_time)[0].meta.name
    extractor.errors[first] = [FatalExtractionError("invalid x-api-key")]

    with pytest.raises(FatalExtractionError):
        pipeline.run_once()
    assert first in drive.in_folder("inbox")


def test_summary_lists_files_sent_to_review_for_notifications(env):
    pipeline, _, _, _ = env

    summary = pipeline.run_once()

    expected = {n for n, (s, _) in EXPECTED_OUTCOMES.items() if s == "needs_review"}
    assert {item.file_name for item in summary.review_items} == expected
    brightline = next(i for i in summary.review_items if i.file_name.startswith("invoice_brightline"))
    assert "Totals don't add up" in brightline.reason
    assert brightline.link.startswith("https://drive.google.com/file/d/")
    assert pipeline.run_once().review_items == []  # nothing new, nothing to notify


def test_max_files_per_run_takes_the_oldest_first(env):
    pipeline, drive, _, _ = env
    pipeline.max_files_per_run = 4

    first = pipeline.run_once()

    assert sum(first.counts.values()) == 4
    assert len(drive.in_folder("inbox")) == len(EXPECTED_OUTCOMES) - 4
    pipeline.run_once()
    pipeline.run_once()
    assert drive.in_folder("inbox") == []


def test_json_state_backend(env, tmp_path):
    pipeline, drive, _, _ = env
    pipeline.state = JsonFileState(tmp_path / "state.json")

    pipeline.run_once()
    reloaded = JsonFileState(tmp_path / "state.json")

    assert all(reloaded.get(file_id).moved for file_id in drive.files)
