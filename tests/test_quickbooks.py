"""QuickBooks Online export: bill contents, vendor matching, no duplicate bills, auth and errors."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from drive_extractor.config import ConfigError, quickbooks_from_env
from drive_extractor.pipeline import Folders, Pipeline
from drive_extractor.quickbooks import (
    BillExporter,
    QuickBooksClient,
    QuickBooksExportError,
    QuickBooksSettings,
    QuickBooksSetupError,
    QuickBooksTransientError,
    normalize_vendor,
)
from drive_extractor.sheets import SheetWriter
from drive_extractor.state import SheetState
from drive_extractor.validation import validate_extraction
from expected_extractions import EXPECTED_OUTCOMES, EXTRACTIONS
from fake_quickbooks import FakeQuickBooks, FakeResponse
from fakes import FakeDrive, FakeExtractor, FakeSpreadsheet

NORTHWIND = "invoice_northwind_office_supply_INV-20417.pdf"
GREENLEAF = "invoice_greenleaf_catering_GL-1182.pdf"


def record(name: str = NORTHWIND, **changes) -> dict:
    data = json.loads(json.dumps(EXTRACTIONS[name]))
    data["invoice"].update(changes)
    result = validate_extraction(data)
    assert result.ok, result.errors
    return result.record


@pytest.fixture
def qbo_settings(tmp_path) -> QuickBooksSettings:
    return QuickBooksSettings(client_id="client-id", client_secret="client-secret", realm_id="realm-1",
                              refresh_token="refresh-1", expense_account="Office Supplies",
                              token_file=tmp_path / "qbo_token.json")


def exporter_for(fake: FakeQuickBooks, settings: QuickBooksSettings) -> BillExporter:
    return BillExporter(QuickBooksClient(settings, session=fake), settings)


# --------------------------------------------------------------------------- bills

def test_creates_vendor_and_an_itemized_bill_that_matches_the_invoice_total(qbo_settings):
    fake = FakeQuickBooks()

    note = exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "https://drive/x")

    assert [v["DisplayName"] for v in fake.vendors] == ["Northwind Office Supply Co."]
    assert fake.vendors[0]["BillAddr"] == {"Line1": "77 Commerce Way, Eugene, OR 97402"}
    (bill,) = fake.bills
    assert note == f"QuickBooks bill {bill['Id']} created for Northwind Office Supply Co. (default account)"
    assert bill["VendorRef"] == {"value": fake.vendors[0]["Id"]}
    assert bill["DocNumber"] == "INV-20417"
    assert (bill["TxnDate"], bill["DueDate"]) == ("2026-11-03", "2026-12-03")
    assert [(line["Description"], line["Amount"]) for line in bill["Line"]] == [
        ("Copy paper, 8.5x11, case of 10 reams", 429.90),
        ("Toner cartridge, black (HP 58A)", 179.00),
        ("Folding table, 6 ft, white", 192.00),
        ("Sales tax", 66.07),
    ]
    assert round(sum(line["Amount"] for line in bill["Line"]), 2) == 866.97
    assert all(line["AccountBasedExpenseLineDetail"]["AccountRef"]["value"] == "7" for line in bill["Line"])
    assert NORTHWIND in bill["PrivateNote"]


def test_no_tax_line_when_the_invoice_has_no_tax(qbo_settings):
    fake = FakeQuickBooks()
    exporter_for(fake, qbo_settings).export_invoice(record(GREENLEAF), GREENLEAF, "link")
    assert [line["Description"] for line in fake.bills[0]["Line"]] == [
        "Volunteer appreciation lunch (boxed, per person)", "Delivery and setup"]


def test_one_line_for_the_total_when_line_items_do_not_reconcile(qbo_settings):
    fake = FakeQuickBooks()
    rec = record()
    rec["line_items_detail"][0]["amount"] = 400.00  # misread line item; header totals still add up

    exporter_for(fake, qbo_settings).export_invoice(rec, NORTHWIND, "link")

    assert [(line["Description"], line["Amount"]) for line in fake.bills[0]["Line"]] == [("Invoice INV-20417", 866.97)]


def test_existing_vendor_is_matched_ignoring_case_punctuation_and_suffixes(qbo_settings):
    fake = FakeQuickBooks(vendors=["northwind office supply"])
    exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link")
    assert len(fake.vendors) == 1
    assert fake.bills[0]["VendorRef"]["value"] == fake.vendors[0]["Id"]


@pytest.mark.parametrize("a, b", [
    ("Northwind Office Supply Co.", "NORTHWIND OFFICE SUPPLY"),
    ("Smith & Sons, LLC", "Smith and Sons"),
    ("Acme Corp", "Acme Corporation"),
])
def test_vendor_names_that_should_match(a, b):
    assert normalize_vendor(a) == normalize_vendor(b)


def test_company_is_not_reduced_to_nothing():
    assert normalize_vendor("Co") == "co"
    assert normalize_vendor("Acme") != normalize_vendor("Acme Two")


def test_does_not_post_the_same_invoice_twice(qbo_settings):
    fake = FakeQuickBooks()
    exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link")

    note = exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link")  # e.g. after a crash

    assert len(fake.bills) == 1
    assert note == f"QuickBooks bill {fake.bills[0]['Id']} already exists, not created again"


def test_same_number_from_a_different_vendor_is_a_different_bill(qbo_settings):
    fake = FakeQuickBooks()
    exporter = exporter_for(fake, qbo_settings)
    exporter.export_invoice(record(), NORTHWIND, "link")
    exporter.export_invoice(record(GREENLEAF, invoice_number="INV-20417"), GREENLEAF, "link")
    assert len(fake.bills) == 2


def test_quotes_in_names_are_escaped_in_queries(qbo_settings):
    fake = FakeQuickBooks()
    exporter_for(fake, qbo_settings).export_invoice(record(invoice_number="O'Brien-7"), NORTHWIND, "link")
    assert any(r"DocNumber = 'O\'Brien-7'" in q for q in fake.queries)
    assert fake.bills[0]["DocNumber"] == "O'Brien-7"


@pytest.mark.parametrize("changes, phrase", [
    ({"invoice_number": None}, "no invoice number"),  # validation requires it; this is the safety net
    ({"currency": "EUR"}, "invoice is in EUR"),
    ({"total": None}, "no positive total"),
])
def test_invoices_that_cannot_be_posted_safely_are_refused(qbo_settings, changes, phrase):
    fake = FakeQuickBooks()
    rec = {**record(), **changes}
    with pytest.raises(QuickBooksExportError, match=phrase):
        exporter_for(fake, qbo_settings).export_invoice(rec, NORTHWIND, "link")
    assert fake.bills == []


def test_unknown_vendor_is_refused_when_vendor_creation_is_off(qbo_settings):
    qbo_settings.create_vendors = False
    fake = FakeQuickBooks()
    with pytest.raises(QuickBooksExportError, match="no QuickBooks vendor matches"):
        exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link")
    assert fake.vendors == [] and fake.bills == []


def test_expense_account_can_be_given_by_id(qbo_settings):
    qbo_settings.expense_account = "8"
    fake = FakeQuickBooks()
    exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link")
    assert fake.bills[0]["Line"][0]["AccountBasedExpenseLineDetail"]["AccountRef"]["value"] == "8"


def test_missing_expense_account_stops_the_run(qbo_settings):
    qbo_settings.expense_account = "Office Supplys"
    with pytest.raises(QuickBooksSetupError, match="No QuickBooks account named 'Office Supplys'"):
        exporter_for(FakeQuickBooks(), qbo_settings).export_invoice(record(), NORTHWIND, "link")


def test_missing_expense_account_lists_the_choices(qbo_settings):
    qbo_settings.expense_account = "Office Supplys"
    with pytest.raises(QuickBooksSetupError, match="expense accounts: Office Supplies, Rent\\.$"):
        exporter_for(FakeQuickBooks(), qbo_settings).check()


def test_check_reports_company_and_account(qbo_settings):
    line = exporter_for(FakeQuickBooks(), qbo_settings).check()
    assert line == "QuickBooks company 'Sandbox Company_US_1' (sandbox); default account 'Office Supplies'"


# --------------------------------------------------------------------------- auth and errors

def test_rotated_refresh_token_is_saved_and_used_next_time(qbo_settings):
    fake = FakeQuickBooks()
    fake.rotate_to = "refresh-2"

    exporter_for(fake, qbo_settings).check()

    saved = json.loads(qbo_settings.token_file.read_text())
    assert saved["refresh_token"] == "refresh-2" and saved["realm_id"] == "realm-1"
    # The old token no longer works; a new process must use the saved one.
    exporter_for(fake, qbo_settings).check()
    assert fake.token_calls == 2


def test_expired_access_token_is_refreshed_once(qbo_settings):
    fake = FakeQuickBooks()
    exporter = exporter_for(fake, qbo_settings)
    exporter.check()
    fake.access_tokens.clear()  # revoked or expired early

    exporter.export_invoice(record(), NORTHWIND, "link")

    assert len(fake.bills) == 1 and fake.token_calls == 2


def test_rejected_refresh_token_stops_the_run(qbo_settings):
    qbo_settings.refresh_token = "stale"
    with pytest.raises(QuickBooksSetupError, match="Get a new refresh token"):
        exporter_for(FakeQuickBooks(), qbo_settings).check()


def test_server_errors_and_rate_limits_are_temporary(qbo_settings):
    fake = FakeQuickBooks()
    exporter = exporter_for(fake, qbo_settings)
    exporter.check()
    fake.fail_next = [FakeResponse(503, text="Service Unavailable")]
    with pytest.raises(QuickBooksTransientError):
        exporter.export_invoice(record(), NORTHWIND, "link")
    fake.fail_next = [FakeResponse(429, text="Too Many Requests")]
    with pytest.raises(QuickBooksTransientError):
        exporter.export_invoice(record(), NORTHWIND, "link")


def test_validation_fault_gives_quickbooks_own_message(qbo_settings):
    fake = FakeQuickBooks()
    exporter = exporter_for(fake, qbo_settings)
    exporter.check()
    fake.fail_next = [FakeResponse(400, {"Fault": {"Error": [
        {"Message": "Business Validation Error", "Detail": "Transaction date is in a closed period"}]}})]
    with pytest.raises(QuickBooksExportError, match="Business Validation Error Transaction date is in a closed period"):
        exporter.export_invoice(record(), NORTHWIND, "link")


# --------------------------------------------------------------------------- settings

def test_settings_off_without_realm(monkeypatch):
    monkeypatch.delenv("QBO_REALM_ID", raising=False)
    assert quickbooks_from_env() is None


def test_settings_name_what_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("QBO_REALM_ID", "123")
    monkeypatch.setenv("QBO_TOKEN_FILE", str(tmp_path / "none.json"))
    for name in ("QBO_CLIENT_ID", "QBO_CLIENT_SECRET", "QBO_EXPENSE_ACCOUNT", "QBO_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError, match="QBO_CLIENT_ID, QBO_CLIENT_SECRET, QBO_EXPENSE_ACCOUNT, QBO_REFRESH_TOKEN"):
        quickbooks_from_env()


# --------------------------------------------------------------------------- whole pipeline

FOLDERS = Folders(inbox="inbox", processed="processed", needs_review="needs_review")


@pytest.fixture
def qbo_env(samples_dir, qbo_settings):
    drive = FakeDrive()
    drive.folders.update({"processed": "Processed", "needs_review": "Needs review"})
    for name in EXPECTED_OUTCOMES:
        drive.add(name, (samples_dir / name).read_bytes())
    spreadsheet = FakeSpreadsheet()
    sheets = SheetWriter(spreadsheet)
    sheets.ensure_tabs()
    fake = FakeQuickBooks()
    pipeline = Pipeline(drive, sheets, FakeExtractor(), SheetState(spreadsheet), FOLDERS, max_attempts=3,
                        clock=lambda: datetime(2026, 12, 8, 9, 30), accounting=exporter_for(fake, qbo_settings))
    return pipeline, drive, spreadsheet, fake


def log_reason(spreadsheet, name: str) -> str:
    return next(r["Reason"] for r in spreadsheet.worksheet("Log").records() if name in r["Source File"])


def test_pipeline_posts_only_valid_invoices(qbo_env):
    pipeline, _, spreadsheet, fake = qbo_env

    summary = pipeline.run_once()

    assert summary.counts == {"processed": 6, "needs_review": 4}  # same sorting as without QuickBooks
    assert sorted(b["DocNumber"] for b in fake.bills) == ["GL-1182", "INV-20417"]  # not BP-5531 (bad totals)
    assert "QuickBooks bill" in log_reason(spreadsheet, NORTHWIND)
    assert sorted(a["file_name"] for a in fake.attachments) == [GREENLEAF, NORTHWIND]  # the PDFs from Drive
    assert log_reason(spreadsheet, NORTHWIND).endswith("; PDF attached")


def test_pipeline_temporary_quickbooks_error_retries_without_duplicates(qbo_env):
    pipeline, drive, spreadsheet, fake = qbo_env
    pipeline.accounting.check()
    fake.fail_next = [FakeResponse(503)] * 2  # both invoices hit a 503 on the first poll

    pipeline.run_once()
    pipeline.run_once()

    assert sorted(b["DocNumber"] for b in fake.bills) == ["GL-1182", "INV-20417"]
    assert len(spreadsheet.worksheet("Invoices").records()) == 2
    assert drive.in_folder("inbox") == []


def test_pipeline_quickbooks_refusal_goes_to_review_with_the_row_kept(qbo_env):
    pipeline, drive, spreadsheet, fake = qbo_env
    changed = json.loads(json.dumps(pipeline.extractor.responses[NORTHWIND]))  # don't edit the shared copy
    changed["invoice"]["currency"] = "CAD"
    pipeline.extractor.responses[NORTHWIND] = changed

    pipeline.run_once()

    assert NORTHWIND in drive.in_folder("needs_review")
    assert log_reason(spreadsheet, NORTHWIND) == (
        "On the Invoices tab, but not sent to QuickBooks: invoice is in CAD, the QuickBooks company uses USD")
    assert any(r["Invoice #"] == "INV-20417" for r in spreadsheet.worksheet("Invoices").records())


def test_pipeline_bad_quickbooks_credentials_stop_the_run(qbo_env, qbo_settings):
    pipeline, drive, _, _ = qbo_env
    pipeline.accounting.client._refresh_token = "revoked"

    with pytest.raises(QuickBooksSetupError):
        pipeline.run_once()
    assert len(drive.in_folder("inbox")) >= 1  # the remaining files wait for the fix


# --------------------------------------------------------------------------- categories

def accounts_of(bill: dict) -> set[str]:
    return {line["AccountBasedExpenseLineDetail"]["AccountRef"]["value"] for line in bill["Line"]}


def test_vendor_accounts_file_sets_the_category(qbo_settings):
    qbo_settings.vendor_accounts = {normalize_vendor("Northwind Office Supply"): "Rent"}
    qbo_settings.vendor_accounts_source = "vendor_accounts.txt"
    fake = FakeQuickBooks()
    note = exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link")
    assert accounts_of(fake.bills[0]) == {"8"}
    assert "(Rent, from vendor_accounts.txt)" in note


def test_follows_the_category_on_the_vendors_last_bill(qbo_settings):
    # A bookkeeper moved Northwind's earlier bill to Rent; the next bill follows.
    fake = FakeQuickBooks(vendors=["Northwind Office Supply Co."])
    fake.bills.append({"Id": "1", "DocNumber": "INV-1", "TxnDate": "2026-10-01",
                       "VendorRef": {"value": fake.vendors[0]["Id"]},
                       "Line": [{"AccountBasedExpenseLineDetail": {"AccountRef": {"value": "8", "name": "Rent"}}}]})
    fake.bills.append({"Id": "2", "DocNumber": "INV-0", "TxnDate": "2026-01-01",
                       "VendorRef": {"value": fake.vendors[0]["Id"]},
                       "Line": [{"AccountBasedExpenseLineDetail": {"AccountRef": {"value": "7"}}}]})
    note = exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link")
    assert accounts_of(fake.bills[-1]) == {"8"}
    assert "(Rent, as on the vendor's last bill)" in note


def test_an_item_based_last_bill_falls_back_to_the_default(qbo_settings):
    fake = FakeQuickBooks(vendors=["Northwind Office Supply Co."])
    fake.bills.append({"Id": "1", "DocNumber": "INV-1", "TxnDate": "2026-10-01",
                       "VendorRef": {"value": fake.vendors[0]["Id"]},
                       "Line": [{"ItemBasedExpenseLineDetail": {"ItemRef": {"value": "3"}}}]})
    exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link")
    assert accounts_of(fake.bills[-1]) == {"7"}


def test_check_rejects_an_unknown_account_in_the_vendor_file(qbo_settings):
    qbo_settings.vendor_accounts = {normalize_vendor("Greenleaf Catering"): "Meals"}
    qbo_settings.vendor_accounts_source = "vendor_accounts.txt"
    with pytest.raises(QuickBooksSetupError, match=r"No QuickBooks account named 'Meals' \(vendor_accounts.txt\)"):
        exporter_for(FakeQuickBooks(), qbo_settings).check()


def test_check_counts_the_vendor_file(qbo_settings):
    qbo_settings.vendor_accounts = {"a": "Rent", "b": "Office Supplies"}
    qbo_settings.vendor_accounts_source = "vendor_accounts.txt"
    line = exporter_for(FakeQuickBooks(), qbo_settings).check()
    assert line.endswith("; 2 vendor(s) with their own account (vendor_accounts.txt)")


def test_vendor_accounts_file_is_read_from_env(tmp_path, monkeypatch):
    path = tmp_path / "accounts.txt"
    path.write_text("# comments are ignored\n\nGreenleaf Catering Inc. = Meals and Entertainment\n", encoding="utf-8")
    for name, value in {"QBO_REALM_ID": "1", "QBO_CLIENT_ID": "a", "QBO_CLIENT_SECRET": "b",
                        "QBO_REFRESH_TOKEN": "c", "QBO_EXPENSE_ACCOUNT": "Office Expenses",
                        "QBO_VENDOR_ACCOUNTS_FILE": str(path)}.items():
        monkeypatch.setenv(name, value)
    settings = quickbooks_from_env()
    assert settings.vendor_accounts == {normalize_vendor("Greenleaf Catering"): "Meals and Entertainment"}
    path.write_text("Greenleaf Catering Meals\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="line 1: expected"):
        quickbooks_from_env()
    monkeypatch.setenv("QBO_VENDOR_ACCOUNTS_FILE", str(tmp_path / "missing.txt"))
    with pytest.raises(ConfigError, match="no such file"):
        quickbooks_from_env()


# --------------------------------------------------------------------------- PDF attachment

def test_attaches_the_pdf_to_the_new_bill(qbo_settings):
    fake = FakeQuickBooks()
    note = exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link", pdf=b"%PDF-1.4 test")
    assert fake.attachments == [{"bill_id": fake.bills[0]["Id"], "file_name": NORTHWIND, "size": 13}]
    assert note.endswith("; PDF attached")


def test_a_failed_attachment_keeps_the_bill_and_says_so(qbo_settings):
    fake = FakeQuickBooks()
    fake.upload_fault = "File too large"
    note = exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link", pdf=b"%PDF")
    assert len(fake.bills) == 1 and fake.attachments == []
    assert note.endswith("; PDF not attached (File too large)")


def test_attachment_can_be_turned_off_and_is_not_repeated_for_an_existing_bill(qbo_settings):
    fake = FakeQuickBooks()
    qbo_settings.attach_pdf = False
    exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link", pdf=b"%PDF")
    assert fake.attachments == []
    qbo_settings.attach_pdf = True
    note = exporter_for(fake, qbo_settings).export_invoice(record(), NORTHWIND, "link", pdf=b"%PDF")
    assert "already exists" in note and fake.attachments == []
