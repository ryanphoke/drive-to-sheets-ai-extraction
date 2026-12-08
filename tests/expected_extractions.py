"""What a correct extraction of each sample PDF looks like, and where it should end up.

The offline tests feed these to the pipeline in place of Claude. The live test
(test_live_claude.py) checks that the real model's output lands in the same place.
"""

from __future__ import annotations

from typing import Any


def _as_schema(value: Any) -> Any:
    """Write values the way the schema makes Claude return them: all strings, "" for missing."""
    if isinstance(value, dict):
        return {k: _as_schema(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_schema(v) for v in value]
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return f"{value:.2f}" if isinstance(value, float) else str(value)
    return value


def _doc(doc_type: str, section: dict[str, Any] | None, notes: str | None = None,
         confidence: str = "high") -> dict[str, Any]:
    section = _as_schema(section) if section else None
    notes = notes or ""
    return {
        "document_type": doc_type,
        "classification_confidence": confidence,
        "invoice": section if doc_type == "invoice" else None,
        "intake_form": section if doc_type == "intake_form" else None,
        "letter": section if doc_type == "letter" else None,
        "notes": notes,
    }


def _item(description: str, quantity: float, unit_price: float, amount: float) -> dict[str, Any]:
    return {"description": description, "quantity": quantity, "unit_price": unit_price, "amount": amount}


EXTRACTIONS: dict[str, dict[str, Any]] = {
    "invoice_northwind_office_supply_INV-20417.pdf": _doc("invoice", {
        "vendor_name": "Northwind Office Supply Co.",
        "vendor_address": "77 Commerce Way, Eugene, OR 97402",
        "invoice_number": "INV-20417",
        "invoice_date": "2026-11-03",
        "due_date": "2026-12-03",
        "bill_to": "Riverbend Community Food Bank, 418 Mill Street, Riverbend, OR 97401",
        "currency": "USD",
        "subtotal": 800.90,
        "tax": 66.07,
        "total": 866.97,
        "line_items": [
            _item("Copy paper, 8.5x11, case of 10 reams", 10, 42.99, 429.90),
            _item("Toner cartridge, black (HP 58A)", 2, 89.50, 179.00),
            _item("Folding table, 6 ft, white", 3, 64.00, 192.00),
        ],
    }),
    "invoice_greenleaf_catering_GL-1182.pdf": _doc("invoice", {
        "vendor_name": "Greenleaf Catering",
        "vendor_address": "1200 Orchard Ave, Springfield, OR 97477",
        "invoice_number": "GL-1182",
        "invoice_date": "2026-11-14",
        "due_date": "2026-12-14",
        "bill_to": "Riverbend Community Food Bank",
        "currency": "USD",
        "subtotal": 597.50,
        "tax": 0,
        "total": 597.50,
        "line_items": [
            _item("Volunteer appreciation lunch (boxed, per person)", 45, 12.50, 562.50),
            _item("Delivery and setup", 1, 35.00, 35.00),
        ],
    }),
    "invoice_brightline_printing_BP-5531.pdf": _doc("invoice", {
        "vendor_name": "Brightline Printing",
        "vendor_address": "9 Press Lane, Eugene, OR 97401",
        "invoice_number": "BP-5531",
        "invoice_date": "2026-11-21",
        "due_date": "2026-12-05",
        "bill_to": "Riverbend Community Food Bank",
        "currency": "USD",
        "subtotal": 450.00,
        "tax": 37.13,
        "total": 512.13,
        "line_items": [
            _item("Tri-fold brochures, full color (per 500)", 2, 160.00, 320.00),
            _item("Event posters, 18x24", 20, 6.50, 130.00),
        ],
    }),
    "intake_form_maria_lopez.pdf": _doc("intake_form", {
        "full_name": "Maria Elena Lopez",
        "date_of_birth": "1986-03-14",
        "email": "maria.lopez@example.com",
        "phone": "(555) 201-4478",
        "address": "2215 Alder St, Apt 4, Riverbend, OR 97401",
        "form_date": "2026-11-18",
        "service_requested": "Weekly food pantry; help applying for SNAP",
        "household_size": 4,
        "referral_source": "School counselor",
        "emergency_contact_name": "Rosa Lopez (sister)",
        "emergency_contact_phone": "(555) 201-9932",
        "consent_signed": True,
    }),
    "intake_form_daniel_okafor.pdf": _doc("intake_form", {
        "full_name": "Daniel Okafor",
        "date_of_birth": "1958-07-02",
        "email": None,
        "phone": "(555) 487-1203",
        "address": "88 Cedar Ct, Riverbend, OR 97401",
        "form_date": "2026-11-20",
        "service_requested": "Utility bill assistance; senior food box",
        "household_size": 1,
        "referral_source": "Senior center flyer",
        "emergency_contact_name": None,
        "emergency_contact_phone": None,
        "consent_signed": True,
    }, notes="No email or emergency contact provided."),
    "intake_form_unsigned_blank.pdf": _doc("intake_form", {
        "full_name": None,
        "date_of_birth": None,
        "email": None,
        "phone": None,
        "address": None,
        "form_date": "2026-11-22",
        "service_requested": "Food pantry",
        "household_size": 3,
        "referral_source": None,
        "emergency_contact_name": None,
        "emergency_contact_phone": None,
        "consent_signed": False,
    }, notes="Form is mostly blank: no name, contact details or signature."),
    "letter_hartwell_foundation_grant_award.pdf": _doc("letter", {
        "sender_name": "Jonathan Hartwell",
        "sender_organization": "The Hartwell Family Foundation",
        "recipient_name": "Ms. Alicia Chen, Riverbend Community Food Bank",
        "letter_date": "2026-11-10",
        "subject": "Grant Award #HFF-2026-044",
        "summary": "The foundation approved a $25,000 grant for the Fresh Produce Access program in 2027. "
                   "The signed grant agreement must be returned by January 15, 2027.",
        "action_required": True,
        "action_deadline": "2027-01-15",
    }),
    "letter_oakridge_lease_renewal.pdf": _doc("letter", {
        "sender_name": "Karen Diaz",
        "sender_organization": "Oakridge Property Management",
        "recipient_name": "Riverbend Community Food Bank",
        "letter_date": "2026-12-01",
        "subject": "Lease renewal - Warehouse Unit B, 420 Mill Street",
        "summary": "The warehouse lease can be renewed for 12 months from March 1, 2027 with rent rising "
                   "from $2,400 to $2,520 per month. Confirm in writing by January 31, 2027.",
        "action_required": True,
        "action_deadline": "2027-01-31",
    }),
    "flyer_winter_coat_drive.pdf": _doc("other", None, notes="Event flyer for a winter coat drive."),
}

# Where each sample should end up, and (for Needs review) a phrase the reason must contain.
EXPECTED_OUTCOMES: dict[str, tuple[str, str | None]] = {
    "invoice_northwind_office_supply_INV-20417.pdf": ("processed", None),
    "invoice_greenleaf_catering_GL-1182.pdf": ("processed", None),
    "intake_form_maria_lopez.pdf": ("processed", None),
    "intake_form_daniel_okafor.pdf": ("processed", None),
    "letter_hartwell_foundation_grant_award.pdf": ("processed", None),
    "letter_oakridge_lease_renewal.pdf": ("processed", None),
    "invoice_brightline_printing_BP-5531.pdf": ("needs_review", "Totals don't add up"),
    "intake_form_unsigned_blank.pdf": ("needs_review", "full_name"),
    "flyer_winter_coat_drive.pdf": ("needs_review", "Not a recognized document type"),
    "meeting_notes.txt": ("needs_review", "Not a PDF"),
}
