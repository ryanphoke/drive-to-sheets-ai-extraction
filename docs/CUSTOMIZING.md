# Adapting it to your documents

## Changes you can make yourself, without code

| Change | Where |
|---|---|
| How Claude reads your documents ("dates are day/month", "Acme's invoice number is the Ref field", "treat delivery notes as other") | `instructions.txt`, plain English, one rule per line. Copy [instructions.example.txt](../instructions.example.txt) to start |
| Which folder is watched, which Sheet is written | `INBOX_FOLDER_ID`, `SPREADSHEET_ID` in `.env` |
| Who is told about documents that need review | `NOTIFY_EMAIL_TO`, `SLACK_WEBHOOK_URL` in `.env` |
| How often it checks | `POLL_INTERVAL_SECONDS` in `.env` (or the Cloud Scheduler schedule) |
| Handwriting or poor scans | `CLAUDE_EFFORT=high` in `.env` |
| QuickBooks default expense account, sandbox or live company | `QBO_EXPENSE_ACCOUNT`, `QBO_ENVIRONMENT` in `.env` |
| A vendor's QuickBooks category | Change the category on one of the vendor's bills in QuickBooks: the next bill follows it. Or list the vendor in `vendor_accounts.txt` (copy [vendor_accounts.example.txt](../vendor_accounts.example.txt)) |
| Attach the invoice PDF to bills, or not | `QBO_ATTACH_PDF` in `.env` |
| Which Gmail label is imported, how often | `LABEL`, `RUN_EVERY_MINUTES` at the top of the Apps Script |

After changing `instructions.txt`, try it on one document first:
`python -m drive_extractor extract path/to/sample.pdf`. Run `python -m drive_extractor check`
to confirm the rules were picked up.

The house rules change *how* existing fields are read. Adding a new field or a new type of
document is a small code change, described below.

---

The three built-in document types (invoices, intake forms, letters) are examples.
Each one is defined in two files:

- [`schema.py`](../src/drive_extractor/schema.py): **what Claude extracts**, and which
  Sheet column each field goes in.
- [`validation.py`](../src/drive_extractor/validation.py): **what counts as good
  enough**. Anything that fails goes to *Needs review*.

The rest (Drive, Sheets, state, retries, notifications) doesn't change.

---

## Add a field

Example: add a **PO number** to invoices.

**1. Tell Claude to extract it** in `INVOICE_SCHEMA` in `schema.py`:

```python
INVOICE_SCHEMA = _obj(
    {
        "vendor_name": STR,
        "invoice_number": STR,
        "po_number": {"type": "string", "description": "Purchase order number, or \"\" if none."},
        ...
```

Every field is a string, and `""` means "not on the document". That keeps the schema
inside the API's limit on optional fields. The `description` is read by Claude, so use
it for anything that isn't obvious.

**2. Give it a column** in `TAB_COLUMNS["invoice"]` in the same file. The list order is
the column order:

```python
("Invoice #", "invoice_number"),
("PO #", "po_number"),
```

**3. Optional: add a rule** in `validation.py`. To make it required:

```python
REQUIRED_FIELDS = {
    "invoice": ("vendor_name", "invoice_number", "invoice_date", "total", "po_number"),
```

Dates go in `DATE_FIELDS`, amounts and counts in `NUMBER_FIELDS`, and yes/no fields in
`BOOL_FIELDS`. Those are converted to real dates, numbers and true/false, and rejected
if they don't convert.

**4. Update the Sheet.** The program refuses to write to a tab whose columns don't
match, so rows can't land in the wrong place. Either rename the old **Invoices** tab
(it's recreated with the new columns on the next run), or insert a **PO #** column in
the same position yourself.

**5. Test it** on a real document before going live:

```bash
python -m drive_extractor extract path/to/invoice.pdf
```

---

## Add a document type

Example: **receipts** (merchant, date, total, payment method).

**In `schema.py`:**

```python
DOCUMENT_TYPES = ("invoice", "intake_form", "letter", "receipt", "other")

RECEIPT_SCHEMA = _obj(
    {
        "merchant": STR,
        "purchase_date": DATE,
        "total": NUM,
        "payment_method": {"type": "string", "enum": ["card", "cash", "check", "other", "unknown"]},
    }
)

EXTRACTION_SCHEMA = _obj(
    {
        ...
        "letter": _nullable(LETTER_SCHEMA),
        "receipt": _nullable(RECEIPT_SCHEMA),
        ...
    }
)

TAB_COLUMNS["receipt"] = [
    ("Merchant", "merchant"),
    ("Date", "purchase_date"),
    ("Total", "total"),
    ("Payment", "payment_method"),
    ("Notes", "notes"),
]
TAB_NAMES["receipt"] = "Receipts"
```

**In `validation.py`**, add a `"receipt"` entry to each rules table:

```python
REQUIRED_FIELDS["receipt"] = ("merchant", "purchase_date", "total")
DATE_FIELDS["receipt"] = ("purchase_date",)
NUMBER_FIELDS["receipt"] = ("total",)
BOOL_FIELDS["receipt"] = ()
```

For a check that's specific to receipts, write a `_check_receipt` function like
`_check_invoice` and call it from `validate_extraction`.

**In `extractor.py`**, describe the new type in `SYSTEM_PROMPT`'s list, so Claude
knows when to use it:

```
- receipt: proof of a payment already made (store or card receipt)
```

A **Receipts** tab is created on the next run. Each document type adds one optional
section to the schema, and the API allows 16 of those, so there's room for about a
dozen types.

---

## Other common changes

| Change | Where |
|---|---|
| Rename a tab | `TAB_NAMES` in `schema.py` (rename the tab in the Sheet to match) |
| Column widths, money columns | `COLUMN_WIDTHS` and `MONEY_COLUMNS` in `schema.py` |
| How strict "totals add up" is | `MONEY_TOLERANCE` in `validation.py` (default 1 cent) |
| Extra instructions for Claude ("dates on our forms are day/month") | `SYSTEM_PROMPT` in `extractor.py` |
| Handwriting or poor scans | `CLAUDE_EFFORT=high` in `.env` |
| How often it checks | `POLL_INTERVAL_SECONDS`, or the Cloud Scheduler schedule |

## Keep the tests passing

The samples and their expected results are in `tests/expected_extractions.py`. After a
change, run `pytest`. If you changed what an existing document type extracts, update
its entries there.
