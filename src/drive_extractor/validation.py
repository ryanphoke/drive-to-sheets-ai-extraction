"""Checks Claude's output before anything is written to the Sheet.

Claude returns JSON that matches the schema, but a valid shape is not the same as
usable data. These rules catch what a bookkeeper would catch: missing required
fields, dates that don't parse, amounts that aren't numbers, and totals that don't
add up. Any error sends the file to "Needs review"; warnings are logged only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .schema import DOCUMENT_TYPES

DATE_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%d %B %Y",
    "%d %b %Y",
    "%Y/%m/%d",
)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MONEY_TOLERANCE = 0.01

REQUIRED_FIELDS = {
    "invoice": ("vendor_name", "invoice_number", "invoice_date", "total"),
    "intake_form": ("full_name", "form_date"),
    "letter": ("sender_name", "letter_date", "summary"),
}
DATE_FIELDS = {
    "invoice": ("invoice_date", "due_date"),
    "intake_form": ("date_of_birth", "form_date"),
    "letter": ("letter_date", "action_deadline"),
}
BOOL_FIELDS = {
    "invoice": (),
    "intake_form": ("consent_signed",),
    "letter": ("action_required",),
}
NUMBER_FIELDS = {
    "invoice": ("subtotal", "tax", "total"),
    "intake_form": ("household_size",),
    "letter": (),
}


@dataclass
class ValidationResult:
    doc_type: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    record: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def reason(self) -> str:
        return "; ".join(self.errors) if self.errors else "; ".join(self.warnings)


def parse_date(value: Any) -> date | None:
    """Parse a date string in any common format. Returns None if it can't."""
    if value is None:
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_number(value: Any) -> float | None:
    """Accept numbers, or strings like "$1,234.50" / "(12.00)". Returns None if not numeric."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("$", "").replace("€", "").replace("£", "")
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").strip()
    try:
        number = float(text)
    except ValueError:
        return None
    return -number if negative else number


def parse_bool(value: Any) -> bool | None:
    """True/False for yes/no answers; None for "unknown", blank, or anything else."""
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    return True if text in ("yes", "true", "y") else False if text in ("no", "false", "n") else None


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def validate_extraction(data: dict[str, Any], today: date | None = None) -> ValidationResult:
    today = today or date.today()
    doc_type = data.get("document_type") or "other"
    result = ValidationResult(doc_type=doc_type)

    if doc_type not in DOCUMENT_TYPES or doc_type == "other":
        result.errors.append("Not a recognized document type (expected an invoice, intake form or letter)")
        return result

    if data.get("classification_confidence") == "low":
        result.errors.append(f"Claude was not confident this is a {doc_type.replace('_', ' ')}")

    section = data.get(doc_type)
    if not isinstance(section, dict):
        result.errors.append(f"No {doc_type} fields were extracted")
        return result

    record = {k: (None if _blank(v) else v) for k, v in section.items()}
    record["notes"] = None if _blank(data.get("notes")) else data.get("notes")

    for name in BOOL_FIELDS[doc_type]:
        record[name] = parse_bool(record.get(name))

    for name in REQUIRED_FIELDS[doc_type]:
        if _blank(record.get(name)):
            result.errors.append(f"Missing required field: {name}")

    for name in DATE_FIELDS[doc_type]:
        raw = record.get(name)
        if _blank(raw):
            record[name] = None
            continue
        parsed = parse_date(raw)
        if parsed is None:
            result.errors.append(f"{name} is not a valid date: {raw!r}")
        else:
            record[name] = parsed.isoformat()

    for name in NUMBER_FIELDS[doc_type]:
        raw = record.get(name)
        if _blank(raw):
            record[name] = None
            continue
        parsed = parse_number(raw)
        if parsed is None:
            result.errors.append(f"{name} is not a number: {raw!r}")
        else:
            record[name] = round(parsed, 2)

    if doc_type == "invoice":
        _check_invoice(record, result, today)
    elif doc_type == "intake_form":
        _check_intake(record, result, today)
    elif doc_type == "letter":
        _check_letter(record, result)

    result.record = record
    return result


def _check_invoice(record: dict[str, Any], result: ValidationResult, today: date) -> None:
    subtotal, tax, total = record.get("subtotal"), record.get("tax"), record.get("total")
    if isinstance(total, float) and total < 0:
        result.errors.append(f"total is negative: {total}")
    if isinstance(subtotal, float) and isinstance(total, float):
        expected = subtotal + (tax if isinstance(tax, float) else 0.0)
        if abs(expected - total) > MONEY_TOLERANCE:
            result.errors.append(
                f"Totals don't add up: subtotal {subtotal:.2f} + tax {tax or 0:.2f} = {expected:.2f}, "
                f"but total is {total:.2f}"
            )

    issued, due = parse_date(record.get("invoice_date")), parse_date(record.get("due_date"))
    if issued and due and due < issued:
        result.errors.append(f"due_date {due} is before invoice_date {issued}")
    if issued and (issued - today).days > 31:
        result.warnings.append(f"invoice_date {issued} is more than a month in the future")

    items = record.get("line_items") or []
    amounts = [parse_number(i.get("amount")) for i in items]
    if items and all(a is not None for a in amounts):
        items_sum = round(sum(amounts), 2)  # type: ignore[arg-type]
        compare_to = subtotal if isinstance(subtotal, float) else total
        if isinstance(compare_to, float) and abs(items_sum - compare_to) > MONEY_TOLERANCE:
            result.warnings.append(f"Line items sum to {items_sum:.2f}, not {compare_to:.2f}")

    # Kept for exporters (QuickBooks bill lines); not written to the Sheet.
    record["line_items_detail"] = [
        {"description": str(i.get("description") or "").strip(), "amount": a} for i, a in zip(items, amounts)
    ]
    record["line_items_count"] = len(items)
    record["line_items_summary"] = "; ".join(
        f"{i.get('description', '').strip()} ({_fmt_amount(i.get('amount'))})" for i in items
    )
    record.pop("line_items", None)
    if not _blank(record.get("currency")):
        record["currency"] = str(record["currency"]).upper()


def _check_intake(record: dict[str, Any], result: ValidationResult, today: date) -> None:
    if _blank(record.get("email")) and _blank(record.get("phone")):
        result.errors.append("No way to contact the client: both email and phone are missing")
    email = record.get("email")
    if not _blank(email) and not EMAIL_RE.match(str(email).strip()):
        result.errors.append(f"email does not look valid: {email!r}")
    dob = parse_date(record.get("date_of_birth"))
    if dob and (dob > today or dob.year < 1900):
        result.errors.append(f"date_of_birth {dob} is not plausible")
    size = record.get("household_size")
    if isinstance(size, float):
        if size < 1 or size != int(size):
            result.errors.append(f"household_size must be a whole number of at least 1: {size}")
        else:
            record["household_size"] = int(size)


def _check_letter(record: dict[str, Any], result: ValidationResult) -> None:
    if record.get("action_required") and not record.get("action_deadline"):
        result.warnings.append("Letter asks for action but no deadline was found")


def _fmt_amount(value: Any) -> str:
    number = parse_number(value)
    return f"{number:.2f}" if number is not None else "?"
