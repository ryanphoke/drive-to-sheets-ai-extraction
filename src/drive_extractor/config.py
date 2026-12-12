"""Settings, read from environment variables (or a .env file in the working folder)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from .notify import SmtpSettings
from .quickbooks import QuickBooksSettings, normalize_vendor

# Accept a full Drive/Sheets URL as well as a bare ID: clients usually paste the URL.
_ID_PATTERNS = (
    re.compile(r"/folders/([A-Za-z0-9_-]+)"),
    re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)"),
    re.compile(r"[?&]id=([A-Za-z0-9_-]+)"),
)


class ConfigError(Exception):
    pass


def extract_id(value: str) -> str:
    value = value.strip()
    for pattern in _ID_PATTERNS:
        match = pattern.search(value)
        if match:
            return match.group(1)
    # A bare ID copied with the end of the URL still attached, e.g. "1AbC?usp=sharing".
    match = re.match(r"[A-Za-z0-9_-]+", value)
    return match.group(0) if match else value


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    # None = use the environment's own Google identity (e.g. the service account a
    # Cloud Run job runs as), so no key file is needed in the cloud.
    service_account_file: Path | None
    inbox_folder_id: str
    spreadsheet_id: str
    processed_folder_id: str | None = None
    needs_review_folder_id: str | None = None
    poll_interval_seconds: int = 180
    state_backend: str = "sheet"
    state_file: Path = Path("state.json")
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "medium"
    claude_refusal_fallback: bool = True
    max_attempts: int = 3
    log_file: Path | None = Path("logs/drive_extractor.log")
    log_level: str = "INFO"
    max_files_per_run: int = 0
    slack_webhook_url: str | None = None
    smtp: SmtpSettings | None = None
    quickbooks: QuickBooksSettings | None = None
    claude_instructions: str = ""
    instructions_source: str | None = None

    @property
    def spreadsheet_url(self) -> str:
        return f"https://docs.google.com/spreadsheets/d/{self.spreadsheet_id}"

    @classmethod
    def from_env(cls, env_file: str | None = ".env") -> "Settings":
        if env_file:
            load_dotenv(env_file)
        in_cloud = bool(os.getenv("CLOUD_RUN_JOB") or os.getenv("K_SERVICE"))
        required = ("INBOX_FOLDER_ID", "SPREADSHEET_ID") if in_cloud else (
            "GOOGLE_SERVICE_ACCOUNT_FILE", "INBOX_FOLDER_ID", "SPREADSHEET_ID")
        missing = [k for k in required if not os.getenv(k)]
        if missing:
            raise ConfigError(f"Missing settings: {', '.join(missing)}. Copy .env.example to .env and fill it in.")
        key_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()

        def optional_id(name: str) -> str | None:
            value = os.getenv(name, "").strip()
            return extract_id(value) if value else None

        state_backend = os.getenv("STATE_BACKEND", "sheet").strip().lower()
        if state_backend not in ("sheet", "file"):
            raise ConfigError("STATE_BACKEND must be 'sheet' or 'file'")
        # In the cloud, logs go to stdout (and from there to Cloud Logging), not a file.
        log_file = os.getenv("LOG_FILE", "" if in_cloud else "logs/drive_extractor.log").strip()
        instructions, instructions_source = instructions_from_env()

        return cls(
            service_account_file=Path(key_file).expanduser() if key_file else None,
            inbox_folder_id=extract_id(os.environ["INBOX_FOLDER_ID"]),
            spreadsheet_id=extract_id(os.environ["SPREADSHEET_ID"]),
            processed_folder_id=optional_id("PROCESSED_FOLDER_ID"),
            needs_review_folder_id=optional_id("NEEDS_REVIEW_FOLDER_ID"),
            poll_interval_seconds=max(30, int(os.getenv("POLL_INTERVAL_SECONDS", "180"))),
            state_backend=state_backend,
            state_file=Path(os.getenv("STATE_FILE", "state.json")),
            claude_model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5").strip(),
            claude_effort=os.getenv("CLAUDE_EFFORT", "medium").strip(),
            claude_refusal_fallback=_bool(os.getenv("CLAUDE_REFUSAL_FALLBACK"), True),
            max_attempts=max(1, int(os.getenv("MAX_ATTEMPTS", "3"))),
            log_file=Path(log_file) if log_file else None,
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
            max_files_per_run=max(0, int(os.getenv("MAX_FILES_PER_RUN", "0") or 0)),
            slack_webhook_url=os.getenv("SLACK_WEBHOOK_URL", "").strip() or None,
            smtp=_smtp_from_env(),
            quickbooks=quickbooks_from_env(),
            claude_instructions=instructions,
            instructions_source=instructions_source,
        )


def read_instructions(path: Path) -> str:
    """House rules for Claude: plain text, one rule per line; lines starting with # are ignored."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line.rstrip() for line in lines if line.strip() and not line.lstrip().startswith("#"))


def instructions_from_env() -> tuple[str, str | None]:
    """House rules from CLAUDE_INSTRUCTIONS (text) or CLAUDE_INSTRUCTIONS_FILE (default instructions.txt).

    Returns the rules and where they came from (None if there are none).
    """
    inline = os.getenv("CLAUDE_INSTRUCTIONS", "").strip()
    if inline:
        return inline.replace("\\n", "\n"), "CLAUDE_INSTRUCTIONS"
    named = os.getenv("CLAUDE_INSTRUCTIONS_FILE", "").strip()
    path = Path(named or "instructions.txt").expanduser()
    if not path.exists():
        if named:
            raise ConfigError(f"CLAUDE_INSTRUCTIONS_FILE is set but {path} does not exist")
        return "", None
    text = read_instructions(path)
    return text, (str(path) if text else None)


def read_vendor_accounts(path: Path) -> dict[str, str]:
    """vendor_accounts.txt: one "Vendor name = QuickBooks account" per line; # starts a comment."""
    accounts: dict[str, str] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        vendor, sep, account = (part.strip() for part in line.partition("="))
        if not sep or not vendor or not account:
            raise ConfigError(f'{path}, line {number}: expected "Vendor name = Account name", got "{line}"')
        accounts[normalize_vendor(vendor)] = account
    return accounts


def quickbooks_from_env() -> QuickBooksSettings | None:
    """QuickBooks export is on when QBO_REALM_ID is set."""
    realm = os.getenv("QBO_REALM_ID", "").strip()
    if not realm:
        return None
    token_file = Path(os.getenv("QBO_TOKEN_FILE", "qbo_token.json").strip() or "qbo_token.json")
    needed = ["QBO_CLIENT_ID", "QBO_CLIENT_SECRET", "QBO_EXPENSE_ACCOUNT"]
    if not token_file.exists():
        needed.append("QBO_REFRESH_TOKEN")
    missing = [n for n in needed if not os.getenv(n, "").strip()]
    if missing:
        raise ConfigError(f"QBO_REALM_ID is set, so these are needed too: {', '.join(missing)}")
    environment = os.getenv("QBO_ENVIRONMENT", "sandbox").strip().lower()
    if environment not in ("sandbox", "production"):
        raise ConfigError("QBO_ENVIRONMENT must be 'sandbox' or 'production'")
    named = os.getenv("QBO_VENDOR_ACCOUNTS_FILE", "").strip()
    accounts_file = Path(named or "vendor_accounts.txt").expanduser()
    if named and not accounts_file.exists():
        raise ConfigError(f"QBO_VENDOR_ACCOUNTS_FILE is set to {named}, but there is no such file")
    vendor_accounts = read_vendor_accounts(accounts_file) if accounts_file.exists() else {}
    return QuickBooksSettings(
        client_id=os.environ["QBO_CLIENT_ID"].strip(),
        client_secret=os.environ["QBO_CLIENT_SECRET"].strip(),
        realm_id=realm,
        refresh_token=os.getenv("QBO_REFRESH_TOKEN", "").strip(),
        expense_account=os.environ["QBO_EXPENSE_ACCOUNT"].strip(),
        environment=environment,
        token_file=token_file,
        create_vendors=_bool(os.getenv("QBO_CREATE_VENDORS"), True),
        home_currency=os.getenv("QBO_HOME_CURRENCY", "USD").strip().upper() or "USD",
        attach_pdf=_bool(os.getenv("QBO_ATTACH_PDF"), True),
        vendor_accounts=vendor_accounts,
        vendor_accounts_source=str(accounts_file) if vendor_accounts else None,
    )


def _smtp_from_env() -> SmtpSettings | None:
    recipients = tuple(a.strip() for a in os.getenv("NOTIFY_EMAIL_TO", "").split(",") if a.strip())
    if not recipients:
        return None
    host = os.getenv("SMTP_HOST", "").strip()
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    missing = [n for n, v in (("SMTP_HOST", host), ("SMTP_USERNAME", username), ("SMTP_PASSWORD", password)) if not v]
    if missing:
        raise ConfigError(f"NOTIFY_EMAIL_TO is set, so these are needed too: {', '.join(missing)}")
    return SmtpSettings(
        host=host,
        port=int(os.getenv("SMTP_PORT", "587") or 587),
        username=username,
        password=password,
        sender=os.getenv("NOTIFY_EMAIL_FROM", "").strip() or username,
        recipients=recipients,
    )
