"""An in-memory stand-in for the QuickBooks Online API, used through a requests-like session."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from drive_extractor.quickbooks import TOKEN_URL


class FakeResponse:
    def __init__(self, status_code: int, body: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._body = body
        self.text = text or (str(body) if body is not None else "")

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


class FakeQuickBooks:
    """Implements token refresh, CompanyInfo, Vendor, Account, Bill and uploads: just what the exporter uses."""

    def __init__(self, vendors: list[str] = (), accounts: dict[str, str] | None = None) -> None:
        self.valid_refresh_tokens = {"refresh-1"}
        self.rotate_to: str | None = None  # next refresh returns this new refresh token
        self.access_tokens: set[str] = set()
        self.vendors: list[dict] = []
        self.accounts = accounts if accounts is not None else {"Office Supplies": "7", "Rent": "8"}
        self.bills: list[dict] = []
        self.attachments: list[dict] = []  # {"bill_id", "file_name", "content_type", "size"}
        self.upload_fault: str | None = None  # set to make the next upload fail
        self.queries: list[str] = []
        self.token_calls = 0
        self.fail_next: list[FakeResponse] = []  # responses returned (in order) before normal handling
        self._ids = 100
        for name in vendors:
            self._add_vendor(name)

    def _id(self) -> str:
        self._ids += 1
        return str(self._ids)

    def _add_vendor(self, name: str) -> dict:
        vendor = {"Id": self._id(), "DisplayName": name}
        self.vendors.append(vendor)
        return vendor

    # --- requests.Session interface
    def post(self, url: str, auth=None, data=None, headers=None, timeout=None) -> FakeResponse:
        assert url == TOKEN_URL
        self.token_calls += 1
        if auth != ("client-id", "client-secret") or data["refresh_token"] not in self.valid_refresh_tokens:
            return FakeResponse(400, {"error": "invalid_grant"}, text='{"error":"invalid_grant"}')
        refresh = data["refresh_token"]
        if self.rotate_to:
            self.valid_refresh_tokens = {self.rotate_to}
            refresh, self.rotate_to = self.rotate_to, None
        access = f"access-{self.token_calls}"
        self.access_tokens.add(access)
        return FakeResponse(200, {"access_token": access, "expires_in": 3600, "refresh_token": refresh})

    def request(self, method: str, url: str, params=None, json=None, files=None, headers=None,
                timeout=None) -> FakeResponse:
        if self.fail_next:
            return self.fail_next.pop(0)
        token = (headers or {}).get("Authorization", "").removeprefix("Bearer ")
        if token not in self.access_tokens:
            return FakeResponse(401, {"Fault": {"Error": [{"Message": "AuthenticationFailed"}]}})
        assert params["minorversion"]
        path = urlparse(url).path.split("/v3/company/realm-1/")[1]
        if method == "GET" and path == "query":
            return FakeResponse(200, {"QueryResponse": self._query(params["query"])})
        if method == "GET" and path.startswith("companyinfo/"):
            return FakeResponse(200, {"CompanyInfo": {"CompanyName": "Sandbox Company_US_1"}})
        if method == "POST" and path == "vendor":
            if any(v["DisplayName"] == json["DisplayName"] for v in self.vendors):
                return FakeResponse(400, {"Fault": {"Error": [{"Message": "Duplicate Name Exists Error",
                                                               "Detail": "The name supplied already exists."}]}})
            vendor = self._add_vendor(json["DisplayName"])
            vendor["BillAddr"] = json.get("BillAddr")
            return FakeResponse(200, {"Vendor": vendor})
        if method == "POST" and path == "bill":
            if not json.get("Line"):
                return FakeResponse(400, {"Fault": {"Error": [{"Message": "Required param missing", "Detail": "Line"}]}})
            bill = {"Id": self._id(), **json}
            names = {i: n for n, i in self.accounts.items()}
            for line in bill["Line"]:  # QuickBooks fills in the account name
                ref = line.get("AccountBasedExpenseLineDetail", {}).get("AccountRef", {})
                if ref.get("value") in names:
                    ref["name"] = names[ref["value"]]
            self.bills.append(bill)
            return FakeResponse(200, {"Bill": bill})
        if method == "POST" and path == "upload":
            import json as jsonlib

            meta = jsonlib.loads(files["file_metadata_01"][1])
            name, content, content_type = files["file_content_01"]
            if self.upload_fault:
                fault, self.upload_fault = self.upload_fault, None
                return FakeResponse(200, {"AttachableResponse": [{"Fault": {"Error": [{"Message": fault}]}}]})
            ref = meta["AttachableRef"][0]["EntityRef"]
            assert ref["type"] == "Bill" and content_type == "application/pdf" and meta["FileName"] == name
            self.attachments.append({"bill_id": ref["value"], "file_name": name, "size": len(content)})
            return FakeResponse(200, {"AttachableResponse": [{"Attachable": {"Id": self._id(), "FileName": name}}]})
        raise AssertionError(f"unexpected call {method} {path}")

    def _query(self, statement: str) -> dict:
        self.queries.append(statement)
        literal = re.search(r"= '((?:[^'\\]|\\.)*)'", statement)
        value = re.sub(r"\\(.)", r"\1", literal.group(1)) if literal else None
        if statement.startswith("select Id, DisplayName from Vendor"):
            start = int(re.search(r"startposition (\d+)", statement).group(1))
            return {"Vendor": self.vendors[start - 1:start - 1 + 1000]} if self.vendors else {}
        if " from Account where Name" in statement:
            account_id = self.accounts.get(value)
            return {"Account": [{"Id": account_id, "Name": value, "AccountType": "Expense"}]} if account_id else {}
        if " from Account where Classification = 'Expense'" in statement:
            return {"Account": [{"Name": n} for n in self.accounts]} if self.accounts else {}
        if " from Account where Id" in statement:
            name = next((n for n, i in self.accounts.items() if i == value), None)
            return {"Account": [{"Id": value, "Name": name, "AccountType": "Expense"}]} if name else {}
        if " from Bill where VendorRef" in statement:
            assert "orderby TxnDate desc" in statement
            found = sorted((b for b in self.bills if b["VendorRef"]["value"] == value),
                           key=lambda b: b.get("TxnDate", ""), reverse=True)
            return {"Bill": found[:1]} if found else {}
        if " from Bill where DocNumber" in statement:
            found = [b for b in self.bills if b["DocNumber"] == value]
            return {"Bill": found} if found else {}
        raise AssertionError(f"unexpected query {statement}")
