from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from drive_extractor.extractor import (
    MAX_PDF_BYTES,
    SYSTEM_PROMPT,
    ClaudeExtractor,
    FatalExtractionError,
    TransientExtractionError,
)
from drive_extractor.schema import EXTRACTION_SCHEMA, MAX_UNION_PARAMETERS
from expected_extractions import EXTRACTIONS

PDF = b"%PDF-1.4 fake"


def response(text: str | None = None, stop_reason: str = "end_turn", stop_details=None):
    content = [SimpleNamespace(type="thinking", thinking="")]
    if text is not None:
        content.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(
        content=content,
        stop_reason=stop_reason,
        stop_details=stop_details,
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=2100, output_tokens=420),
    )


class FakeMessages:
    def __init__(self, result):
        self.result = result
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def make(result, **kwargs) -> tuple[ClaudeExtractor, FakeMessages]:
    messages = FakeMessages(result)
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    return ClaudeExtractor(client=client, **kwargs), messages


def api_error(cls, status: int, message: str = "boom"):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    body = {"type": "error", "error": {"type": "x", "message": message}}
    return cls(message, response=httpx2.Response(status, request=request, json=body), body=body)


def test_request_sends_pdf_and_schema():
    extractor, messages = make(response(json.dumps(EXTRACTIONS["intake_form_maria_lopez.pdf"])))
    extractor.extract(PDF, "form.pdf")

    request = messages.requests[0]
    assert request["model"] == "claude-opus-5-5"
    document = request["messages"][0]["content"][0]
    assert document["type"] == "document"
    assert document["source"]["media_type"] == "application/pdf"
    assert base64.b64decode(document["source"]["data"]) == PDF
    assert request["output_config"]["format"] == {"type": "json_schema", "schema": EXTRACTION_SCHEMA}
    assert request["output_config"]["effort"] == "medium"
    assert request["fallbacks"] == "default"
    assert request["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in request and "temperature" not in request


def test_fallback_can_be_turned_off():
    extractor, messages = make(response("{}"), refusal_fallback=False)
    extractor.extract(PDF, "x.pdf")
    assert "fallbacks" not in messages.requests[0] and "betas" not in messages.requests[0]


def test_parses_json_output():
    data = EXTRACTIONS["invoice_northwind_office_supply_INV-20417.pdf"]
    extractor, _ = make(response(json.dumps(data)))
    result = extractor.extract(PDF, "inv.pdf")
    assert result.ok and result.data == data
    assert (result.input_tokens, result.output_tokens) == (2100, 420)


@pytest.mark.parametrize(
    "resp, phrase",
    [
        (response(stop_reason="refusal", stop_details=SimpleNamespace(category="cyber")), "declined"),
        (response('{"document_type": "inv', stop_reason="max_tokens"), "cut off"),
        (response("not json"), "invalid JSON"),
        (response(None), "no extraction"),
    ],
)
def test_bad_responses_become_review_reasons(resp, phrase):
    extractor, _ = make(resp)
    result = extractor.extract(PDF, "x.pdf")
    assert not result.ok and phrase in result.error


def test_rejected_pdf_goes_to_review():
    extractor, _ = make(api_error(anthropic.BadRequestError, 400, "The PDF is password protected"))
    result = extractor.extract(PDF, "x.pdf")
    assert not result.ok and "password protected" in result.error


@pytest.mark.parametrize(
    "error",
    [
        api_error(anthropic.RateLimitError, 429),
        api_error(anthropic.InternalServerError, 500),
        api_error(anthropic.APIStatusError, 529, "Overloaded"),
    ],
)
def test_temporary_api_errors_are_retried(error):
    extractor, _ = make(error)
    with pytest.raises(TransientExtractionError):
        extractor.extract(PDF, "x.pdf")


def test_connection_error_is_retried():
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    extractor, _ = make(anthropic.APIConnectionError(request=request))
    with pytest.raises(TransientExtractionError):
        extractor.extract(PDF, "x.pdf")


def test_bad_api_key_is_fatal():
    extractor, _ = make(api_error(anthropic.AuthenticationError, 401, "invalid x-api-key"))
    with pytest.raises(FatalExtractionError):
        extractor.extract(PDF, "x.pdf")


def test_missing_credentials_is_fatal():
    extractor, _ = make(TypeError('"Could not resolve authentication method. Expected one of api_key..."'))
    with pytest.raises(FatalExtractionError, match="No Claude credentials"):
        extractor.extract(PDF, "x.pdf")


def test_oversized_pdf_is_not_sent():
    extractor, messages = make(response("{}"))
    result = extractor.extract(b"0" * (MAX_PDF_BYTES + 1), "huge.pdf")
    assert not result.ok and "too large" in result.error
    assert messages.requests == []


def test_schema_is_closed_and_fully_required():
    """Structured outputs need additionalProperties: false and every property required."""

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(EXTRACTION_SCHEMA)


def test_schema_stays_under_the_union_limit():
    """The API rejects schemas with more than 16 nullable / union-typed parameters."""

    def count(node) -> int:
        if isinstance(node, dict):
            here = 1 if ("anyOf" in node or isinstance(node.get("type"), list)) else 0
            return here + sum(count(v) for v in node.values())
        if isinstance(node, list):
            return sum(count(v) for v in node)
        return 0

    assert count(EXTRACTION_SCHEMA) <= MAX_UNION_PARAMETERS


def test_house_rules_are_added_to_the_system_prompt():
    rules = "Dates on our documents are day/month/year."
    extractor, messages = make(response(json.dumps(EXTRACTIONS["intake_form_maria_lopez.pdf"])), instructions=rules)
    extractor.extract(PDF, "form.pdf")
    system = messages.requests[0]["system"]
    assert system.startswith(SYSTEM_PROMPT)
    assert system.rstrip().endswith(rules)
    assert "never" in system.split(SYSTEM_PROMPT)[1]   # the no-guessing rule still wins


def test_no_house_rules_means_the_standard_prompt():
    extractor, messages = make(response(json.dumps(EXTRACTIONS["intake_form_maria_lopez.pdf"])), instructions="  \n")
    extractor.extract(PDF, "form.pdf")
    assert messages.requests[0]["system"] == SYSTEM_PROMPT
