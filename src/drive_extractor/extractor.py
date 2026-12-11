"""Sends a PDF to Claude and gets back structured JSON.

Claude reads PDFs directly (text and page images), so there is no OCR step. The
response format is constrained to EXTRACTION_SCHEMA with structured outputs, so the
reply is always parseable JSON of the right shape; validation.py then checks the values.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from typing import Any

import anthropic

from .schema import EXTRACTION_SCHEMA

log = logging.getLogger(__name__)

# The API accepts requests up to 32 MB; base64 adds about a third on top of the PDF.
MAX_PDF_BYTES = 22 * 1024 * 1024
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM_PROMPT = """\
You extract data from business documents for a small organization's records.

Each document is one of:
- invoice: a bill from a vendor asking for payment
- intake_form: a form a client or applicant filled in to request a service
- letter: correspondence (grant awards, notices, requests, renewals, etc.)
- other: anything else (receipts, flyers, notes, blank or unreadable pages)

Fill in only the section for the document's type and set the other sections to null.

Rules:
- Copy values as they appear on the document. Never guess or invent a value: if a
  field is missing, blank, or illegible, use an empty string "" (or "unknown" for
  yes/no fields) and mention it in "notes".
- Write dates as YYYY-MM-DD. If a date is ambiguous (for example 04/05/2026 with no
  other clues), use the US month/day reading and say so in "notes".
- Write amounts as plain numbers without currency symbols or thousands separators.
  Use the amounts printed on the document; do not recalculate or correct them.
- For a letter, "summary" is one or two sentences on what the letter says and what,
  if anything, the recipient needs to do.
- Set classification_confidence to "low" if you are unsure of the document type or
  the document is mostly unreadable.
"""

HOUSE_RULES_INTRO = (
    "House rules from the organization. Follow them, except that you must still never "
    "guess or invent a value:"
)


def system_prompt(instructions: str = "") -> str:
    """The fixed prompt, plus the organization's own rules (instructions.txt) if any."""
    instructions = instructions.strip()
    return f"{SYSTEM_PROMPT}\n{HOUSE_RULES_INTRO}\n{instructions}\n" if instructions else SYSTEM_PROMPT


class TransientExtractionError(Exception):
    """A temporary problem (rate limit, network, server error). Retry later."""


class FatalExtractionError(Exception):
    """A configuration problem (bad API key). Stop the run; no file is at fault."""


@dataclass
class ExtractionResult:
    data: dict[str, Any] | None
    error: str | None = None
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def ok(self) -> bool:
        return self.data is not None


class ClaudeExtractor:
    def __init__(
        self,
        client: anthropic.Anthropic | None = None,
        model: str = "claude-opus-5-5",
        effort: str = "medium",
        refusal_fallback: bool = True,
        max_tokens: int = 16000,
        instructions: str = "",
    ) -> None:
        self.client = client or anthropic.Anthropic()
        self.model = model
        self.effort = effort
        self.refusal_fallback = refusal_fallback
        self.max_tokens = max_tokens
        self.system = system_prompt(instructions)

    def build_request(self, pdf_bytes: bytes, filename: str) -> dict[str, Any]:
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": self.system,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "document",
                            "source": {
                                "type": "base64",
                                "media_type": "application/pdf",
                                "data": base64.standard_b64encode(pdf_bytes).decode("ascii"),
                            },
                            "title": filename,
                        },
                        {"type": "text", "text": f"Extract the fields from this document ({filename})."},
                    ],
                }
            ],
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA},
            },
        }
        if self.refusal_fallback:
            # If a safety classifier declines the request, the API retries it on another
            # model inside the same call instead of returning nothing.
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"
        return request

    def extract(self, pdf_bytes: bytes, filename: str) -> ExtractionResult:
        if len(pdf_bytes) > MAX_PDF_BYTES:
            return ExtractionResult(None, f"PDF is too large to send ({len(pdf_bytes) / 1_048_576:.1f} MB)")

        request = self.build_request(pdf_bytes, filename)
        try:
            response = self.client.beta.messages.create(**request)
        except anthropic.BadRequestError as exc:
            # The request itself is unacceptable (corrupt or encrypted PDF, too many
            # pages...). Retrying won't help, so a person needs to look at it.
            return ExtractionResult(None, f"Claude rejected the document: {_api_message(exc)}")
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            # A setup problem, not a document problem: stop instead of failing every file.
            raise FatalExtractionError(f"Claude credentials were rejected: {_api_message(exc)}") from exc
        except anthropic.RateLimitError as exc:
            raise TransientExtractionError("Claude rate limit reached") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500 or exc.status_code in (408, 409, 429):
                raise TransientExtractionError(f"Claude API error {exc.status_code}") from exc
            return ExtractionResult(None, f"Claude API error {exc.status_code}: {_api_message(exc)}")
        except anthropic.APIConnectionError as exc:
            raise TransientExtractionError(f"Could not reach the Claude API: {exc}") from exc
        except TypeError as exc:
            # The SDK raises this when it finds no API key, token or `ant auth login` profile.
            if "authentication method" in str(exc):
                raise FatalExtractionError("No Claude credentials found") from exc
            raise

        usage = getattr(response, "usage", None)
        result = ExtractionResult(
            data=None,
            model=getattr(response, "model", self.model),
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
        )

        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            result.error = f"Claude declined to process this document (category: {category or 'unspecified'})"
            return result
        if response.stop_reason == "max_tokens":
            result.error = "Claude's answer was cut off (max_tokens reached)"
            return result

        text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), None)
        if not text:
            result.error = "Claude returned no extraction"
            return result
        try:
            result.data = json.loads(text)
        except json.JSONDecodeError as exc:
            result.error = f"Claude returned invalid JSON: {exc}"
        return result


def _api_message(exc: anthropic.APIStatusError) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
    return str(exc)
