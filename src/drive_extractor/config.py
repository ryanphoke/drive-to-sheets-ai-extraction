"""Settings, read from environment variables (or a .env file in the working folder)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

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
    service_account_file: Path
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

    @classmethod
    def from_env(cls, env_file: str | None = ".env") -> "Settings":
        if env_file:
            load_dotenv(env_file)
        missing = [k for k in ("GOOGLE_SERVICE_ACCOUNT_FILE", "INBOX_FOLDER_ID", "SPREADSHEET_ID") if not os.getenv(k)]
        if missing:
            raise ConfigError(f"Missing settings: {', '.join(missing)}. Copy .env.example to .env and fill it in.")

        def optional_id(name: str) -> str | None:
            value = os.getenv(name, "").strip()
            return extract_id(value) if value else None

        state_backend = os.getenv("STATE_BACKEND", "sheet").strip().lower()
        if state_backend not in ("sheet", "file"):
            raise ConfigError("STATE_BACKEND must be 'sheet' or 'file'")
        log_file = os.getenv("LOG_FILE", "logs/drive_extractor.log").strip()

        return cls(
            service_account_file=Path(os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"]).expanduser(),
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
        )
