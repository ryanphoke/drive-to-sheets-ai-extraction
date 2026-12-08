from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "scripts"))


@pytest.fixture(scope="session")
def samples_dir() -> Path:
    """The sample documents, generated on first use if samples/ is empty."""
    if not any(SAMPLES.glob("*.pdf")):
        from make_sample_pdfs import build

        build(SAMPLES)
    return SAMPLES
