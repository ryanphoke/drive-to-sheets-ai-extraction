"""Send processed invoices to QuickBooks Online as bills (optional).

Each invoice that passes validation becomes one bill:

- **Vendor:** matched to an existing QuickBooks vendor by name, ignoring case, punctuation
  and endings like "Inc." or "Co." ("Northwind Office Supply Co." matches "Northwind
  Office Supply"). A missing vendor is created, unless QBO_CREATE_VENDORS=false.
- **Lines:** one per line item when the items add up to the subtotal, plus a "Sales tax"
  line, so the bill total always equals the invoice total. Otherwise there is a single
  line for the total.
- **Category (expense account):** from vendor_accounts.txt if the vendor is listed there;
  otherwise the category on the vendor's most recent bill in QuickBooks, so a bookkeeper's
  correction is followed from then on; otherwise QBO_EXPENSE_ACCOUNT.
- **The original PDF** is attached to the bill (QBO_ATTACH_PDF=false turns this off).
- **No duplicate bills:** before creating a bill, it looks for one with the same invoice
  number and vendor. A retry after a crash or a network error never posts the invoice
  twice.

Invoices it can't post safely (no invoice number, a different currency, QuickBooks
rejects the bill) stay on the Invoices tab and go to "Needs review" with the reason.

Auth is OAuth 2.0. QuickBooks issues a new refresh token from time to time and the old
one stops working, so the latest one is saved to QBO_TOKEN_FILE after every refresh.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import requests

log = logging.getLogger(__name__)

TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
API_BASES = {
    "sandbox": "https://sandbox-quickbooks.api.intuit.com",
    "production": "https://quickbooks.api.intuit.com",
}
MINOR_VERSION = "75"
DOC_NUMBER_MAX = 21  # QuickBooks' limit for a bill's reference number
TRANSIENT_STATUS = (429, 500, 502, 503, 504)

# Endings ignored when matching vendor names.
_VENDOR_SUFFIXES = ("incorporated", "corporation", "company", "limited", "inc", "llc", "ltd", "corp", "co", "lp", "llp")


class QuickBooksError(Exception):
    """Base class."""


class QuickBooksSetupError(QuickBooksError):
    """Credentials or settings are wrong. Every invoice would fail, so the run stops."""


class QuickBooksTransientError(QuickBooksError):
    """Rate limit, server or network error. Retry on the next poll."""


class QuickBooksExportError(QuickBooksError):
    """This invoice can't be posted (rejected by QuickBooks, or unsafe to post). Needs review."""


@dataclass
class QuickBooksSettings:
    client_id: str
    client_secret: str
    realm_id: str
    refresh_token: str
    expense_account: str  # account name as shown in QuickBooks, or its numeric ID
    environment: str = "sandbox"
    token_file: Path = Path("qbo_token.json")
    create_vendors: bool = True
    home_currency: str = "USD"
    attach_pdf: bool = True
    # normalized vendor name -> account name or ID, from vendor_accounts.txt
    vendor_accounts: dict[str, str] = field(default_factory=dict)
    vendor_accounts_source: str | None = None


def normalize_vendor(name: str) -> str:
    words = re.sub(r"[^a-z0-9 ]+", " ", name.lower().replace("&", " and ")).split()
    while len(words) > 1 and words[-1] in _VENDOR_SUFFIXES:
        words.pop()
    return "".join(words)


def _quote(value: str) -> str:
    """A string literal for QuickBooks' query language."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


# --------------------------------------------------------------------------- client

class QuickBooksClient:
    """The few QuickBooks Online API calls this program needs."""

    def __init__(self, settings: QuickBooksSettings, session: requests.Session | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        if settings.environment not in API_BASES:
            raise QuickBooksSetupError("QBO_ENVIRONMENT must be 'sandbox' or 'production'")
        self.settings = settings
        self.session = session or requests.Session()
        self.clock = clock
        self.base = f"{API_BASES[settings.environment]}/v3/company/{settings.realm_id}"
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._refresh_token = self._load_refresh_token()

    # --- tokens
    def _load_refresh_token(self) -> str:
        path = self.settings.token_file
        if path.exists():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                if saved.get("realm_id") == self.settings.realm_id and saved.get("refresh_token"):
                    return saved["refresh_token"]
            except ValueError:
                log.warning("%s is not valid JSON; using QBO_REFRESH_TOKEN instead", path)
        if not self.settings.refresh_token:
            raise QuickBooksSetupError("No QuickBooks refresh token: set QBO_REFRESH_TOKEN (see README)")
        return self.settings.refresh_token

    def _save_refresh_token(self, token: str) -> None:
        path = self.settings.token_file
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps({"realm_id": self.settings.realm_id, "refresh_token": token,
                                   "saved_at": int(self.clock())}), encoding="utf-8")
        tmp.replace(path)

    def _refresh(self) -> None:
        try:
            response = self.session.post(
                TOKEN_URL,
                auth=(self.settings.client_id, self.settings.client_secret),
                data={"grant_type": "refresh_token", "refresh_token": self._refresh_token},
                headers={"Accept": "application/json"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise QuickBooksTransientError(f"Cannot reach QuickBooks sign-in: {exc}") from exc
        if response.status_code in TRANSIENT_STATUS:
            raise QuickBooksTransientError(f"QuickBooks sign-in returned {response.status_code}")
        if response.status_code != 200:
            raise QuickBooksSetupError(
                "QuickBooks rejected the app credentials or refresh token "
                f"({response.status_code}: {response.text[:200]}). Get a new refresh token (README, QuickBooks step 3)."
            )
        body = response.json()
        self._access_token = body["access_token"]
        self._expires_at = self.clock() + int(body.get("expires_in", 3600)) - 60
        new_refresh = body.get("refresh_token")
        if new_refresh and new_refresh != self._refresh_token:
            self._refresh_token = new_refresh
            self._save_refresh_token(new_refresh)
            log.info("Saved the new QuickBooks refresh token to %s", self.settings.token_file)

    # --- requests
    def _request(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None,
                 files: dict | None = None, retry_auth: bool = True) -> dict:
        if not self._access_token or self.clock() >= self._expires_at:
            self._refresh()
        try:
            extra = {"files": files} if files is not None else {"json": body}
            response = self.session.request(
                method,
                f"{self.base}/{path}",
                params={**(params or {}), "minorversion": MINOR_VERSION},
                headers={"Authorization": f"Bearer {self._access_token}", "Accept": "application/json"},
                timeout=60 if files is not None else 30,
                **extra,
            )
        except requests.RequestException as exc:
            raise QuickBooksTransientError(f"Cannot reach QuickBooks: {exc}") from exc
        if response.status_code == 401 and retry_auth:
            self._access_token = None  # expired early or revoked: refresh once and retry
            return self._request(method, path, params=params, body=body, files=files, retry_auth=False)
        if response.status_code == 401:
            raise QuickBooksSetupError("QuickBooks refused the access token after a refresh")
        if response.status_code == 403:
            raise QuickBooksSetupError(f"QuickBooks denied access to company {self.settings.realm_id} (403)")
        if response.status_code in TRANSIENT_STATUS:
            raise QuickBooksTransientError(f"QuickBooks returned {response.status_code}")
        if response.status_code >= 400:
            raise QuickBooksExportError(f"QuickBooks rejected the request: {_fault_message(response)}")
        return response.json()

    def query(self, statement: str) -> dict:
        return self._request("GET", "query", params={"query": statement}).get("QueryResponse", {})

    def company_name(self) -> str:
        info = self._request("GET", f"companyinfo/{self.settings.realm_id}")
        return info.get("CompanyInfo", {}).get("CompanyName", "?")

    def vendors(self) -> list[dict]:
        found: list[dict] = []
        start = 1
        while True:
            page = self.query(f"select Id, DisplayName from Vendor startposition {start} maxresults 1000").get("Vendor", [])
            found += page
            if len(page) < 1000:
                return found
            start += 1000

    def create_vendor(self, name: str, address: str | None) -> dict:
        body: dict[str, Any] = {"DisplayName": name[:500]}
        if address:
            body["BillAddr"] = {"Line1": address[:500]}
        return self._request("POST", "vendor", body=body)["Vendor"]

    def find_account(self, name_or_id: str) -> dict | None:
        if name_or_id.isdigit():
            rows = self.query(f"select Id, Name, AccountType from Account where Id = {_quote(name_or_id)}")
        else:
            rows = self.query(f"select Id, Name, AccountType from Account where Name = {_quote(name_or_id)}")
        accounts = rows.get("Account", [])
        return accounts[0] if accounts else None

    def expense_account_names(self) -> list[str]:
        rows = self.query("select Name from Account where Classification = 'Expense' maxresults 1000")
        return sorted(account["Name"] for account in rows.get("Account", []))

    def bills_with_number(self, doc_number: str) -> list[dict]:
        return self.query(f"select Id, DocNumber, VendorRef from Bill where DocNumber = {_quote(doc_number)}").get("Bill", [])

    def create_bill(self, body: dict) -> dict:
        return self._request("POST", "bill", body=body)["Bill"]

    def latest_bill_for_vendor(self, vendor_id: str) -> dict | None:
        bills = self.query(f"select * from Bill where VendorRef = {_quote(vendor_id)} "
                           "orderby TxnDate desc maxresults 1").get("Bill", [])
        return bills[0] if bills else None

    def attach_pdf(self, bill_id: str, file_name: str, pdf: bytes) -> str:
        """Upload a PDF and attach it to a bill. Returns the attachment's ID."""
        meta = {"AttachableRef": [{"EntityRef": {"type": "Bill", "value": bill_id}}],
                "FileName": file_name, "ContentType": "application/pdf"}
        files = {"file_metadata_01": (None, json.dumps(meta), "application/json"),
                 "file_content_01": (file_name, pdf, "application/pdf")}
        result = self._request("POST", "upload", files=files).get("AttachableResponse", [{}])[0]
        if "Fault" in result:
            errors = result["Fault"].get("Error", [{}])
            raise QuickBooksExportError(" ".join(p for p in (errors[0].get("Message"), errors[0].get("Detail")) if p))
        return result.get("Attachable", {}).get("Id", "?")


def _fault_message(response: requests.Response) -> str:
    try:
        errors = response.json().get("Fault", {}).get("Error", [])
        if errors:
            first = errors[0]
            return " ".join(p for p in (first.get("Message"), first.get("Detail")) if p)[:300]
    except ValueError:
        pass
    return f"{response.status_code}: {response.text[:200]}"


# --------------------------------------------------------------------------- exporter

class BillExporter:
    """Turns one validated invoice record into one QuickBooks bill."""

    def __init__(self, client: QuickBooksClient, settings: QuickBooksSettings) -> None:
        self.client = client
        self.settings = settings
        self._vendors: dict[str, dict] | None = None  # normalized name -> vendor
        self._account_id: str | None = None  # QBO_EXPENSE_ACCOUNT, looked up once
        self._accounts: dict[str, dict] = {}  # vendor_accounts.txt value -> account

    @property
    def name(self) -> str:
        return "QuickBooks"

    def check(self) -> str:
        """Connect, and confirm the expense account exists. Returns a one-line description."""
        company = self.client.company_name()
        account = self._expense_account()
        line = f"QuickBooks company '{company}' ({self.settings.environment}); default account '{account['Name']}'"
        if self.settings.vendor_accounts:
            for value in sorted(set(self.settings.vendor_accounts.values())):
                self._named_account(value)
            line += (f"; {len(self.settings.vendor_accounts)} vendor(s) with their own account "
                     f"({self.settings.vendor_accounts_source})")
        return line

    def _named_account(self, name_or_id: str) -> dict:
        if name_or_id not in self._accounts:
            account = self.client.find_account(name_or_id)
            if not account:
                names = self.client.expense_account_names()
                listed = ("The company's expense accounts: " + ", ".join(names) + ".") if names else ""
                raise QuickBooksSetupError(
                    f"No QuickBooks account named '{name_or_id}' ({self.settings.vendor_accounts_source}). {listed}".rstrip()
                )
            self._accounts[name_or_id] = account
        return self._accounts[name_or_id]

    def _account_for(self, vendor: dict, vendor_name: str) -> tuple[str, str]:
        """The expense account for this vendor's bill, and where the choice came from."""
        listed = self.settings.vendor_accounts.get(normalize_vendor(vendor_name)) or \
            self.settings.vendor_accounts.get(normalize_vendor(vendor["DisplayName"]))
        if listed:
            account = self._named_account(listed)
            return account["Id"], f"{account['Name']}, from {self.settings.vendor_accounts_source}"
        previous = self.client.latest_bill_for_vendor(vendor["Id"])
        for line in (previous or {}).get("Line", []):
            ref = line.get("AccountBasedExpenseLineDetail", {}).get("AccountRef", {})
            if ref.get("value"):
                return ref["value"], f"{ref.get('name') or 'account ' + ref['value']}, as on the vendor's last bill"
        return self._account_id, "default account"  # type: ignore[return-value]

    def _expense_account(self) -> dict:
        account = self.client.find_account(self.settings.expense_account)
        if not account:
            names = self.client.expense_account_names()
            listed = ("The company's expense accounts: " + ", ".join(names) + ".") if names else ""
            raise QuickBooksSetupError(
                f"No QuickBooks account named '{self.settings.expense_account}'. "
                f"Set QBO_EXPENSE_ACCOUNT to an expense account's exact name or ID. {listed}".rstrip()
            )
        self._account_id = account["Id"]
        return account

    def _vendor(self, name: str, address: str | None) -> dict:
        if self._vendors is None:
            self._vendors = {normalize_vendor(v["DisplayName"]): v for v in self.client.vendors()}
        key = normalize_vendor(name)
        if key in self._vendors:
            return self._vendors[key]
        if not self.settings.create_vendors:
            raise QuickBooksExportError(f"no QuickBooks vendor matches '{name}' (QBO_CREATE_VENDORS is off)")
        vendor = self.client.create_vendor(name, address)
        log.info("Created QuickBooks vendor %r (id %s)", vendor["DisplayName"], vendor["Id"])
        self._vendors[key] = vendor
        return vendor

    def export_invoice(self, record: dict[str, Any], source_name: str, source_link: str,
                       pdf: bytes | None = None) -> str:
        """Create the bill (or find the one already created). Returns a note for the Log tab."""
        vendor_name = (record.get("vendor_name") or "").strip()
        number = (record.get("invoice_number") or "").strip()
        total = _number(record.get("total"))
        currency = (record.get("currency") or "").upper()
        if not vendor_name:
            raise QuickBooksExportError("no vendor name")
        if not number:
            raise QuickBooksExportError("no invoice number, so a duplicate bill can't be ruled out")
        if total is None or total <= 0:
            raise QuickBooksExportError("no positive total")
        if currency and currency != self.settings.home_currency.upper():
            raise QuickBooksExportError(f"invoice is in {currency}, the QuickBooks company uses {self.settings.home_currency}")

        if self._account_id is None:
            self._expense_account()
        vendor = self._vendor(vendor_name, record.get("vendor_address"))
        doc_number = number[:DOC_NUMBER_MAX]

        for bill in self.client.bills_with_number(doc_number):
            if bill.get("VendorRef", {}).get("value") == vendor["Id"]:
                return f"QuickBooks bill {bill['Id']} already exists, not created again"

        account_id, account_note = self._account_for(vendor, vendor_name)
        body: dict[str, Any] = {
            "VendorRef": {"value": vendor["Id"]},
            "DocNumber": doc_number,
            "Line": self._lines(record, total, account_id),
            "PrivateNote": f"Imported from {source_name} ({source_link})"[:4000],
        }
        if record.get("invoice_date"):
            body["TxnDate"] = record["invoice_date"]
        if record.get("due_date"):
            body["DueDate"] = record["due_date"]
        bill = self.client.create_bill(body)
        log.info("%s: QuickBooks bill %s created (%s, %.2f, %s)", source_name, bill["Id"], vendor["DisplayName"],
                 total, account_note)
        note = f"QuickBooks bill {bill['Id']} created for {vendor['DisplayName']} ({account_note})"
        if pdf and self.settings.attach_pdf:
            # The bill exists either way; a failed upload is reported, not retried.
            try:
                self.client.attach_pdf(bill["Id"], source_name, pdf)
                note += "; PDF attached"
            except QuickBooksError as exc:
                log.warning("%s: bill %s created, but the PDF was not attached: %s", source_name, bill["Id"], exc)
                note += f"; PDF not attached ({exc})"
        return note

    @staticmethod
    def _line(amount: float, description: str, account_id: str) -> dict[str, Any]:
        return {
            "DetailType": "AccountBasedExpenseLineDetail",
            "Amount": round(amount, 2),
            "Description": description[:4000],
            "AccountBasedExpenseLineDetail": {"AccountRef": {"value": account_id}},
        }

    def _lines(self, record: dict[str, Any], total: float, account_id: str) -> list[dict[str, Any]]:
        """Itemized lines when they reconcile to the total, otherwise one line for the total."""
        items = record.get("line_items_detail") or []
        amounts = [_number(i.get("amount")) for i in items]
        tax = _number(record.get("tax")) or 0.0
        if items and all(a is not None for a in amounts):
            lines = [self._line(a, (i.get("description") or "Item").strip() or "Item", account_id)  # type: ignore[arg-type]
                     for i, a in zip(items, amounts)]
            if tax:
                lines.append(self._line(tax, "Sales tax", account_id))
            # Exact to the cent: the bill must total what the vendor is owed.
            if abs(sum(line["Amount"] for line in lines) - total) < 0.005:
                return lines
        return [self._line(total, f"Invoice {record.get('invoice_number')}", account_id)]
