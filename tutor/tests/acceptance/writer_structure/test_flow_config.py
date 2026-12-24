"""Which models are declared to accept pictures."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_model_capabilities_file_lists_vision_models():
    cap = json.loads((ROOT / "plugin" / "runtime" / "model_capabilities.json").read_text(encoding="utf-8"))
    assert cap.get("gemini-3.8-flash", {}).get("vision") is True
    assert cap.get("gemini-4-hydrogen", {}).get("vision") is True
    assert cap.get("gpt-6-astra", {}).get("vision") is True
    assert cap.get("gpt-6.1-sol", {}).get("vision") is True
    assert cap.get("deepseek-flash", {}).get("vision") is True
    # The repository names models only; provider prefixes belong to a deployment's own file.
    assert not [name for name in cap if "/" in name]
