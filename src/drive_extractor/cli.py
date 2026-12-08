"""Command line entry point.

    python -m drive_extractor check          verify the Google + Claude setup
    python -m drive_extractor run            poll forever (every POLL_INTERVAL_SECONDS)
    python -m drive_extractor run --once     one pass, for cron / Task Scheduler
    python -m drive_extractor extract FILE   try the extraction on a local PDF (no Google needed)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

import anthropic
import gspread
from dotenv import load_dotenv
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account
from googleapiclient.errors import HttpError

from .config import ConfigError, Settings
from .drive import DriveClient
from .extractor import ClaudeExtractor, FatalExtractionError
from .logging_setup import setup_logging
from .pipeline import Folders, Pipeline
from .sheets import SheetWriter
from .state import JsonFileState, SheetState
from .validation import validate_extraction

log = logging.getLogger("drive_extractor")

SCOPES = ["https://www.googleapis.com/auth/drive", "https://www.googleapis.com/auth/spreadsheets"]


def load_credentials(settings: Settings):
    if not settings.service_account_file.exists():
        raise ConfigError(f"Service account key not found: {settings.service_account_file}")
    return service_account.Credentials.from_service_account_file(str(settings.service_account_file), scopes=SCOPES)


def make_extractor(model: str, effort: str, fallback: bool) -> ClaudeExtractor:
    return ClaudeExtractor(model=model, effort=effort, refusal_fallback=fallback)


def build_pipeline(settings: Settings) -> Pipeline:
    creds = load_credentials(settings)
    drive = DriveClient(creds)
    spreadsheet = gspread.authorize(creds).open_by_key(settings.spreadsheet_id)
    sheets = SheetWriter(spreadsheet)
    sheets.ensure_tabs()
    state = SheetState(spreadsheet) if settings.state_backend == "sheet" else JsonFileState(settings.state_file)
    folders = Folders(
        inbox=settings.inbox_folder_id,
        processed=settings.processed_folder_id or drive.find_or_create_folder("Processed", settings.inbox_folder_id),
        needs_review=settings.needs_review_folder_id
        or drive.find_or_create_folder("Needs review", settings.inbox_folder_id),
    )
    extractor = make_extractor(settings.claude_model, settings.claude_effort, settings.claude_refusal_fallback)
    return Pipeline(drive, sheets, extractor, state, folders, max_attempts=settings.max_attempts)


# --------------------------------------------------------------------------- run

def cmd_run(settings: Settings, once: bool) -> int:
    pipeline = build_pipeline(settings)
    if once:
        log.info("Single pass over Drive folder %s", settings.inbox_folder_id)
    else:
        log.info("Watching Drive folder %s every %ds (Ctrl+C to stop)",
                 settings.inbox_folder_id, settings.poll_interval_seconds)
    while True:
        try:
            summary = pipeline.run_once()
            log.info("Poll complete: %s", summary)
            if once:
                return 1 if summary.counts.get("error") else 0
        except FatalExtractionError as exc:
            log.error("%s. Run `ant auth login` or set ANTHROPIC_API_KEY, then try again.", exc)
            return 2
        except RefreshError as exc:
            log.error("Google rejected the service account key (%s). Run `check` for details.", exc)
            return 2
        except Exception:
            if once:
                log.exception("Poll failed")
                return 1
            log.exception("Poll failed; will try again in %ds", settings.poll_interval_seconds)
        try:
            time.sleep(settings.poll_interval_seconds)
        except KeyboardInterrupt:
            log.info("Stopped")
            return 0


# --------------------------------------------------------------------------- check

def _ok(msg: str) -> None:
    print(f"  [ OK ] {msg}")


def _fail(msg: str, fix: str) -> None:
    print(f"  [FAIL] {msg}\n         Fix: {fix}")


def _google_api_hint(exc: Exception, api: str) -> str | None:
    text = str(exc)
    if "SERVICE_DISABLED" in text or "accessNotConfigured" in text or "has not been used" in text:
        return f"Enable the {api} API for your Google Cloud project (README step 2), wait a minute, and retry."
    return None


def cmd_check(settings: Settings) -> int:
    print("Checking setup...\n")
    failures = 0

    try:
        creds = load_credentials(settings)
        email = json.loads(settings.service_account_file.read_text(encoding="utf-8"))["client_email"]
        _ok(f"Service account key loaded: {email}")
    except (ConfigError, ValueError, KeyError) as exc:
        _fail(str(exc), "Download a JSON key for the service account (README step 4) and set GOOGLE_SERVICE_ACCOUNT_FILE.")
        return 1

    try:
        creds.refresh(GoogleAuthRequest())
        _ok("Google accepted the service account key")
    except RefreshError as exc:
        _fail(f"Google rejected the service account key: {exc.args[0] if exc.args else exc}",
              "The key or service account may have been deleted or disabled. Create a new JSON key "
              "(README step 4). Also check that this computer's clock is correct.")
        return 1
    except TransportError as exc:
        _fail(f"Cannot reach Google: {exc}", "Check the internet connection or proxy settings.")
        return 1

    share_fix = f"Share it with {email} as Editor (README steps 6 and 8)."
    drive = DriveClient(creds)
    folders_ok = False
    try:
        folder = drive.get_folder(settings.inbox_folder_id)
        if folder.get("mimeType") != "application/vnd.google-apps.folder":
            _fail(f"INBOX_FOLDER_ID points at a file, not a folder ({folder.get('name')})", "Use the folder's URL or ID.")
            failures += 1
        else:
            _ok(f"Inbox folder: {folder['name']}")
            folders_ok = True
    except HttpError as exc:
        failures += 1
        _fail(f"Cannot open the inbox folder ({exc.status_code})", _google_api_hint(exc, "Google Drive") or share_fix)

    if folders_ok:
        for label, configured in (("Processed", settings.processed_folder_id),
                                  ("Needs review", settings.needs_review_folder_id)):
            try:
                folder_id = configured or drive.find_or_create_folder(label, settings.inbox_folder_id)
                name = drive.get_folder(folder_id)["name"]
                _ok(f"{label} folder: {name}")
            except HttpError as exc:
                failures += 1
                _fail(f"Cannot open or create the {label} folder ({exc.status_code})",
                      f"Create a '{label}' folder inside the inbox folder by hand, or check sharing. {share_fix}")
        pdfs = [f for f in drive.list_files(settings.inbox_folder_id) if f.is_pdf]
        _ok(f"{len(pdfs)} PDF(s) waiting in the inbox")

    try:
        spreadsheet = gspread.authorize(creds).open_by_key(settings.spreadsheet_id)
        SheetWriter(spreadsheet).ensure_tabs()
        if settings.state_backend == "sheet":
            SheetState(spreadsheet)
        _ok(f"Spreadsheet: {spreadsheet.title} (tabs ready)")
    except gspread.exceptions.SpreadsheetNotFound:
        failures += 1
        _fail("Spreadsheet not found", share_fix)
    except ConfigError as exc:
        failures += 1
        _fail("Spreadsheet layout is out of date", str(exc))
    except gspread.exceptions.APIError as exc:
        failures += 1
        _fail(f"Cannot open the spreadsheet: {exc}", _google_api_hint(exc, "Google Sheets") or share_fix)

    try:
        model = anthropic.Anthropic().models.retrieve(settings.claude_model)
        _ok(f"Claude API reachable, model {model.id}")
    except anthropic.AuthenticationError:
        failures += 1
        _fail("Claude rejected the credentials", "Run `ant auth login`, or set ANTHROPIC_API_KEY in .env (README step 9).")
    except anthropic.NotFoundError:
        failures += 1
        _fail(f"Model {settings.claude_model} not available to this account", "Check CLAUDE_MODEL in .env.")
    except (anthropic.AnthropicError, TypeError) as exc:
        failures += 1
        message = "No Claude credentials found" if "authentication method" in str(exc) else f"Claude API: {exc}"
        _fail(message, "Run `ant auth login`, or set ANTHROPIC_API_KEY in .env (README step 9).")

    print("\nAll checks passed. Start it with: python -m drive_extractor run" if not failures
          else f"\n{failures} check(s) failed.")
    return 0 if not failures else 1


# --------------------------------------------------------------------------- extract

def cmd_extract(path: Path) -> int:
    extractor = make_extractor(
        os.getenv("CLAUDE_MODEL", "claude-opus-5-5"),
        os.getenv("CLAUDE_EFFORT", "medium"),
        os.getenv("CLAUDE_REFUSAL_FALLBACK", "true").lower() in ("1", "true", "yes", "on"),
    )
    if not path.is_file():
        print(f"File not found: {path}", file=sys.stderr)
        return 2
    try:
        result = extractor.extract(path.read_bytes(), path.name)
    except FatalExtractionError as exc:
        print(f"{exc}. Run `ant auth login`, or set ANTHROPIC_API_KEY (in .env or the environment).", file=sys.stderr)
        return 2
    if not result.ok:
        print(json.dumps({"status": "needs_review", "reason": result.error}, indent=2))
        return 1
    validation = validate_extraction(result.data or {})
    print(json.dumps(
        {
            "status": "processed" if validation.ok else "needs_review",
            "document_type": validation.doc_type,
            "errors": validation.errors,
            "warnings": validation.warnings,
            "record": validation.record,
            "raw_extraction": result.data,
            "tokens": {"input": result.input_tokens, "output": result.output_tokens},
        },
        indent=2,
        default=str,
    ))
    return 0 if validation.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="drive_extractor", description="Google Drive PDFs -> Claude -> Google Sheets")
    parser.add_argument("--env-file", default=".env", help="settings file (default: .env)")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="poll the inbox folder")
    run.add_argument("--once", action="store_true", help="do a single pass and exit")
    sub.add_parser("check", help="verify Google and Claude setup")
    extract = sub.add_parser("extract", help="extract fields from a local PDF and print them")
    extract.add_argument("pdf", type=Path)
    args = parser.parse_args(argv)

    if args.command == "extract":
        load_dotenv(args.env_file)
        setup_logging(os.getenv("LOG_LEVEL", "WARNING"))
        return cmd_extract(args.pdf)

    try:
        settings = Settings.from_env(args.env_file)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if args.command == "check":
        setup_logging("WARNING")
        return cmd_check(settings)

    setup_logging(settings.log_level, settings.log_file)
    try:
        return cmd_run(settings, args.once)
    except ConfigError as exc:
        log.error("Configuration error: %s", exc)
        return 2
    except RefreshError as exc:
        log.error("Google rejected the service account key (%s). Run `check` for details.", exc)
        return 2
    except gspread.exceptions.SpreadsheetNotFound:
        log.error("Spreadsheet %s not found. Run `check` for details.", settings.spreadsheet_id)
        return 2
    except KeyboardInterrupt:
        log.info("Stopped")
        return 0
