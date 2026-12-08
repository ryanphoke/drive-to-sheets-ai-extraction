"""The fixed set of fields Claude extracts, and how they map to Sheet columns.

One JSON schema covers all three document types. Claude fills in the section that
matches the document it sees and sets the other two to null. That keeps it to one API
call per file and lets Claude do the classification itself.
"""

from __future__ import annotations

from typing import Any

DOCUMENT_TYPES = ("invoice", "intake_form", "letter", "other")


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def _obj(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


# The API allows at most 16 nullable/union parameters per schema, so leaf fields are
# plain strings with "" meaning "not on the document". validation.py turns them into
# numbers, dates and booleans, and rejects values that don't convert.
MAX_UNION_PARAMETERS = 16

STR = {"type": "string"}
NUM = {"type": "string", "description": "Number as printed, without currency symbols, or \"\" if absent."}
BOOL = {"type": "string", "enum": ["yes", "no", "unknown"]}
DATE = {"type": "string", "description": "Date as YYYY-MM-DD, or \"\" if absent."}

INVOICE_SCHEMA = _obj(
    {
        "vendor_name": STR,
        "vendor_address": STR,
        "invoice_number": STR,
        "invoice_date": DATE,
        "due_date": DATE,
        "bill_to": STR,
        "currency": {"type": "string", "description": "ISO 4217 code, e.g. USD, or \"\" if not shown."},
        "subtotal": NUM,
        "tax": NUM,
        "total": NUM,
        "line_items": {
            "type": "array",
            "items": _obj(
                {
                    "description": STR,
                    "quantity": NUM,
                    "unit_price": NUM,
                    "amount": NUM,
                }
            ),
        },
    }
)

INTAKE_FORM_SCHEMA = _obj(
    {
        "full_name": STR,
        "date_of_birth": DATE,
        "email": STR,
        "phone": STR,
        "address": STR,
        "form_date": DATE,
        "service_requested": STR,
        "household_size": NUM,
        "referral_source": STR,
        "emergency_contact_name": STR,
        "emergency_contact_phone": STR,
        "consent_signed": BOOL,
    }
)

LETTER_SCHEMA = _obj(
    {
        "sender_name": STR,
        "sender_organization": STR,
        "recipient_name": STR,
        "letter_date": DATE,
        "subject": STR,
        "summary": STR,
        "action_required": BOOL,
        "action_deadline": DATE,
    }
)

EXTRACTION_SCHEMA: dict[str, Any] = _obj(
    {
        "document_type": {"type": "string", "enum": list(DOCUMENT_TYPES)},
        "classification_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "invoice": _nullable(INVOICE_SCHEMA),
        "intake_form": _nullable(INTAKE_FORM_SCHEMA),
        "letter": _nullable(LETTER_SCHEMA),
        "notes": {
            "type": "string",
            "description": "Anything illegible, ambiguous or missing that a human should know, or \"\".",
        },
    }
)

# ---------------------------------------------------------------------------
# Sheet layout: one tab per document type, plus a Log tab and a hidden state tab.
# ---------------------------------------------------------------------------

# Every data tab starts with a link to the file and ends with the technical columns,
# so what people read first is the document's own fields, most useful first.
FIRST_COLUMNS = ["Source File"]
LAST_COLUMNS = ["Processed At", "Drive File ID"]
FILE_ID_HEADER = "Drive File ID"

TAB_COLUMNS: dict[str, list[tuple[str, str]]] = {
    # doc_type -> [(column header, field name in the validated record)]
    "invoice": [
        ("Vendor", "vendor_name"),
        ("Invoice #", "invoice_number"),
        ("Invoice Date", "invoice_date"),
        ("Due Date", "due_date"),
        ("Total", "total"),
        ("Currency", "currency"),
        ("Subtotal", "subtotal"),
        ("Tax", "tax"),
        ("Line Items", "line_items_count"),
        ("Line Item Detail", "line_items_summary"),
        ("Bill To", "bill_to"),
        ("Vendor Address", "vendor_address"),
        ("Notes", "notes"),
    ],
    "intake_form": [
        ("Full Name", "full_name"),
        ("Form Date", "form_date"),
        ("Service Requested", "service_requested"),
        ("Phone", "phone"),
        ("Email", "email"),
        ("Household Size", "household_size"),
        ("Date of Birth", "date_of_birth"),
        ("Address", "address"),
        ("Referral Source", "referral_source"),
        ("Emergency Contact", "emergency_contact_name"),
        ("Emergency Phone", "emergency_contact_phone"),
        ("Consent Signed", "consent_signed"),
        ("Notes", "notes"),
    ],
    "letter": [
        ("Letter Date", "letter_date"),
        ("From", "sender_name"),
        ("Organization", "sender_organization"),
        ("Subject", "subject"),
        ("Action Required", "action_required"),
        ("Action Deadline", "action_deadline"),
        ("Summary", "summary"),
        ("To", "recipient_name"),
        ("Notes", "notes"),
    ],
}

TAB_NAMES = {"invoice": "Invoices", "intake_form": "Intake Forms", "letter": "Letters"}
LOG_TAB = "Log"
LOG_COLUMNS = ["Source File", "Status", "Document Type", "Reason", "Moved To", "Timestamp", FILE_ID_HEADER]
STATE_TAB = "_state"
STATE_COLUMNS = ["file_id", "file_name", "md5", "outcome", "destination", "recorded_at", "moved"]

# Display settings applied when a tab is created.
MONEY_COLUMNS = ("Total", "Subtotal", "Tax")
DEFAULT_COLUMN_WIDTH = 110
COLUMN_WIDTHS = {
    "Source File": 280, "Vendor": 200, "Bill To": 240, "Vendor Address": 240, "Line Item Detail": 320,
    "Full Name": 170, "Service Requested": 280, "Email": 210, "Address": 260, "Emergency Contact": 170,
    "From": 160, "Organization": 220, "Subject": 280, "Summary": 420, "To": 220,
    "Reason": 460, "Notes": 320, "Processed At": 150, "Timestamp": 150, "Drive File ID": 140,
}


def headers_for(doc_type: str) -> list[str]:
    return FIRST_COLUMNS + [header for header, _ in TAB_COLUMNS[doc_type]] + LAST_COLUMNS
