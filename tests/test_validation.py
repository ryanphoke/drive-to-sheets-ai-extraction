from __future__ import annotations

import copy
from datetime import date

import pytest

from drive_extractor.validation import parse_date, parse_number, validate_extraction
from expected_extractions import EXPECTED_OUTCOMES, EXTRACTIONS

TODAY = date(2026, 12, 8)


def sample(name: str) -> dict:
    return copy.deepcopy(EXTRACTIONS[name])


INVOICE = "invoice_northwind_office_supply_INV-20417.pdf"
INTAKE = "intake_form_maria_lopez.pdf"
LETTER = "letter_hartwell_foundation_grant_award.pdf"


@pytest.mark.parametrize("name", sorted(EXTRACTIONS))
def test_expected_outcome_for_each_sample(name):
    status, phrase = EXPECTED_OUTCOMES[name]
    result = validate_extraction(sample(name), today=TODAY)
    assert result.ok == (status == "processed"), result.errors
    if phrase:
        assert phrase in result.reason()


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026-11-03", date(2026, 11, 3)),
        ("11/14/2026", date(2026, 11, 14)),
        ("November 10, 2026", date(2026, 11, 10)),
        ("Nov 10, 2026", date(2026, 11, 10)),
        ("10 November 2026", date(2026, 11, 10)),
        ("2026-02-30", None),
        ("next Tuesday", None),
        (None, None),
    ],
)
def test_parse_date(text, expected):
    assert parse_date(text) == expected


@pytest.mark.parametrize(
    "value, expected",
    [(12, 12.0), (12.5, 12.5), ("$1,234.50", 1234.5), ("(10.00)", -10.0), ("abc", None), (True, None), (None, None)],
)
def test_parse_number(value, expected):
    assert parse_number(value) == expected


def test_invoice_record_is_normalized():
    data = sample(INVOICE)
    data["invoice"]["invoice_date"] = "11/03/2026"
    data["invoice"]["total"] = "$866.97"
    data["invoice"]["currency"] = "usd"
    result = validate_extraction(data, today=TODAY)
    assert result.ok
    assert result.record["invoice_date"] == "2026-11-03"
    assert result.record["total"] == 866.97
    assert result.record["currency"] == "USD"
    assert result.record["line_items_count"] == 3
    assert "Toner cartridge, black (HP 58A) (179.00)" in result.record["line_items_summary"]
    assert "line_items" not in result.record


@pytest.mark.parametrize("field", ["vendor_name", "invoice_number", "invoice_date", "total"])
def test_invoice_required_fields(field):
    data = sample(INVOICE)
    data["invoice"][field] = None
    result = validate_extraction(data, today=TODAY)
    assert f"Missing required field: {field}" in result.errors


def test_invoice_total_must_be_a_number():
    data = sample(INVOICE)
    data["invoice"]["total"] = "see attached"
    assert "total is not a number: 'see attached'" in validate_extraction(data, today=TODAY).errors


def test_invoice_unparseable_date():
    data = sample(INVOICE)
    data["invoice"]["due_date"] = "upon receipt"
    assert any("due_date is not a valid date" in e for e in validate_extraction(data, today=TODAY).errors)


def test_invoice_due_before_issue():
    data = sample(INVOICE)
    data["invoice"]["due_date"] = "2026-10-01"
    assert any("before invoice_date" in e for e in validate_extraction(data, today=TODAY).errors)


def test_invoice_without_subtotal_still_passes():
    data = sample(INVOICE)
    data["invoice"]["subtotal"] = None
    data["invoice"]["tax"] = None
    data["invoice"]["line_items"] = []
    assert validate_extraction(data, today=TODAY).ok


def test_line_item_mismatch_is_only_a_warning():
    data = sample(INVOICE)
    data["invoice"]["line_items"][0]["amount"] = 400.00
    result = validate_extraction(data, today=TODAY)
    assert result.ok
    assert any("Line items sum" in w for w in result.warnings)


def test_intake_needs_contact_details():
    data = sample(INTAKE)
    data["intake_form"]["email"] = None
    data["intake_form"]["phone"] = "  "
    assert any("No way to contact" in e for e in validate_extraction(data, today=TODAY).errors)


def test_intake_bad_email():
    data = sample(INTAKE)
    data["intake_form"]["email"] = "maria.lopez at example"
    assert any("email does not look valid" in e for e in validate_extraction(data, today=TODAY).errors)


def test_intake_future_birth_date():
    data = sample(INTAKE)
    data["intake_form"]["date_of_birth"] = "2030-01-01"
    assert any("date_of_birth" in e for e in validate_extraction(data, today=TODAY).errors)


def test_intake_household_size_is_whole_number():
    data = sample(INTAKE)
    data["intake_form"]["household_size"] = 2.5
    assert any("household_size" in e for e in validate_extraction(data, today=TODAY).errors)


def test_letter_requires_summary():
    data = sample(LETTER)
    data["letter"]["summary"] = ""
    assert "Missing required field: summary" in validate_extraction(data, today=TODAY).errors


def test_letter_action_without_deadline_warns():
    data = sample(LETTER)
    data["letter"]["action_deadline"] = None
    result = validate_extraction(data, today=TODAY)
    assert result.ok and result.warnings


def test_low_confidence_goes_to_review():
    data = sample(LETTER)
    data["classification_confidence"] = "low"
    assert not validate_extraction(data, today=TODAY).ok


def test_missing_section_goes_to_review():
    data = sample(LETTER)
    data["letter"] = None
    assert "No letter fields were extracted" in validate_extraction(data, today=TODAY).errors
