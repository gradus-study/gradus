"""Only ModelGateway / JevClient may speak to model endpoints."""

from __future__ import annotations

from pathlib import Path

import tm

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
SERVICE = ROOT / "service"
ALLOWED = {
    PLUGIN / "tm" / "infra" / "model_gateway.py",
    PLUGIN / "tm" / "infra" / "judge.py",
}
# The retrieval bridge legitimately speaks httpx to DeepTutor's internal
# retrieval endpoints; it is not a model exit. Model endpoint literals there
# are still rejected by the first gate below.
RETRIEVAL_HTTPX = {SERVICE / "tm_service" / "bridge.py"}
FORBIDDEN = ("/chat/completions", "/responses", "/api/alpha/decisions")


def _production_python_files():
    for root in (PLUGIN, SERVICE):
        for path in root.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            yield path


def test_model_endpoint_literals_live_only_in_the_two_exit_classes():
    offenders = []
    for path in _production_python_files():
        if path in ALLOWED:
            continue
        text = path.read_text(encoding="utf-8")
        for needle in FORBIDDEN:
            if needle in text:
                offenders.append(f"{path.relative_to(ROOT)}: {needle}")
    assert offenders == []


def test_httpx_and_openai_imports_live_only_in_the_two_exit_classes():
    offenders = []
    for path in _production_python_files():
        if path in ALLOWED:
            continue
        text = path.read_text(encoding="utf-8")
        if path not in RETRIEVAL_HTTPX and (
            "import httpx" in text or "from httpx" in text
        ):
            offenders.append(f"{path.relative_to(ROOT)}: httpx")
        if "import openai" in text or "from openai" in text or "AsyncOpenAI" in text:
            offenders.append(f"{path.relative_to(ROOT)}: openai")
    assert offenders == []


def test_tm_public_exits_are_only_gateway_and_jev():
    assert "ModelGateway" in tm.__all__
    assert "JevClient" in tm.__all__
    assert "LlmTransport" not in tm.__all__
    assert "JudgeClient" not in tm.__all__
    assert not hasattr(tm, "LlmTransport")
    assert not hasattr(tm, "JudgeClient")
