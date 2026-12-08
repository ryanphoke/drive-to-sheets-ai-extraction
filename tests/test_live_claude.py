"""Runs the real Claude extraction on every sample PDF (costs a few cents).

    RUN_LIVE_CLAUDE=1 pytest -m live -v

Needs Claude credentials (`ant auth login` or ANTHROPIC_API_KEY). Skipped otherwise.
"""

from __future__ import annotations

import os

import pytest

from drive_extractor.extractor import ClaudeExtractor
from drive_extractor.validation import validate_extraction
from expected_extractions import EXPECTED_OUTCOMES, EXTRACTIONS

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.getenv("RUN_LIVE_CLAUDE") != "1", reason="set RUN_LIVE_CLAUDE=1 to call the Claude API"),
]

PDF_SAMPLES = sorted(name for name in EXPECTED_OUTCOMES if name.endswith(".pdf"))


@pytest.fixture(scope="module")
def extractor():
    return ClaudeExtractor(model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5"))


@pytest.mark.parametrize("name", PDF_SAMPLES)
def test_sample_lands_in_expected_folder(extractor, samples_dir, name):
    result = extractor.extract((samples_dir / name).read_bytes(), name)
    assert result.ok, result.error

    expected_status, phrase = EXPECTED_OUTCOMES[name]
    validation = validate_extraction(result.data)
    print(f"\n{name}: {validation.doc_type} errors={validation.errors} warnings={validation.warnings}")
    assert validation.doc_type == EXTRACTIONS[name]["document_type"]
    assert validation.ok == (expected_status == "processed"), validation.errors
    if phrase:
        assert phrase in validation.reason()
