"""Byte-for-byte JEV request-body goldens captured through httpx.MockTransport.

Regenerate only
with ``UPDATE_JEV_GOLDEN=1`` when the JEV wire contract itself intentionally
changes; changing them to make a refactor pass would defeat the test.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from deeptutor.learning import fill_blank_jev
from deeptutor.services.jev.config import DEFAULT_JEV_MODEL
from deeptutor.services.rag.pipelines.cheap_first import web_fallback
from deeptutor.services.rag.pipelines.cheap_first.config import CheapFirstConfig
from deeptutor.services.rag.pipelines.cheap_first.judge import JevJudge

GOLDEN_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "jev_golden"
JEV_URL = "https://openrouter.ai/api/alpha/decisions"
JEV_MODEL = DEFAULT_JEV_MODEL
JEV_KEY = "synthetic-jev-key"
ENV = {"OPENROUTER_API_KEY": JEV_KEY}
CAPTURED: list[bytes] = []


def _config() -> CheapFirstConfig:
    return CheapFirstConfig(
        jev_url=JEV_URL,
        jev_model=JEV_MODEL,
        jev_api_key_env="OPENROUTER_API_KEY",
        judge_timeout_seconds=20.0,
    )


def _answer_for(question: dict[str, object]) -> dict[str, object]:
    kind = str(question.get("type") or "")
    if kind == "score":
        return {"score": 1.0}
    if kind == "choice":
        criteria = question.get("criteria")
        choice = next(iter(criteria), "c1") if isinstance(criteria, dict) else "c1"
        return {"choice": choice}
    return {"noul": 0.5}


def _handler(request: httpx.Request) -> httpx.Response:
    CAPTURED.append(request.content)
    assert str(request.url) == JEV_URL
    assert request.headers["authorization"] == f"Bearer {JEV_KEY}"
    body = json.loads(request.content)
    answers = {
        key: _answer_for(question)
        for key, question in (body.get("questions") or {}).items()
    }
    return httpx.Response(
        200,
        json={"answers": answers, "usage": {"input_tokens": 11, "cost": 0.001}},
    )


@pytest.fixture(autouse=True)
def _mock_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    real_client = httpx.AsyncClient

    def factory(*args, **kwargs):  # noqa: ANN001, ANN202
        kwargs["transport"] = httpx.MockTransport(_handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.setenv("DEEPTUTOR_CHEAP_FIRST_JEV_URL", JEV_URL)
    monkeypatch.setenv("DEEPTUTOR_CHEAP_FIRST_JEV_MODEL", JEV_MODEL)
    monkeypatch.setenv("DEEPTUTOR_CHEAP_FIRST_JEV_API_KEY_ENV", "OPENROUTER_API_KEY")
    monkeypatch.setenv("OPENROUTER_API_KEY", JEV_KEY)
    CAPTURED.clear()


def _last_body() -> bytes:
    assert len(CAPTURED) == 1, f"expected one physical request, got {len(CAPTURED)}"
    return CAPTURED.pop()


def _run_judge_bodies() -> dict[str, bytes]:
    config = _config()
    judge = JevJudge(config, environ=ENV)
    bodies: dict[str, bytes] = {}

    asyncio.run(judge.score("特征值怎么求", ["候选甲", "候选乙"], max_requests=1))
    bodies["judge_score"] = _last_body()

    figure = SimpleNamespace(
        caption="矩阵的特征值示意",
        page_context="第 3 页 特征值与特征向量",
        visual_kind="diagram",
    )
    asyncio.run(judge.select_figures("特征值怎么求", [figure], max_requests=1))
    bodies["judge_figure"] = _last_body()
    return bodies


def _run_web_bodies() -> dict[str, bytes]:
    client = web_fallback.FallbackJevClient(_config())
    bodies: dict[str, bytes] = {}

    asyncio.run(
        client.judge_web(
            query="特征值怎么求",
            intent=None,
            items=[
                {
                    "title": "特征值",
                    "domain": "example.test",
                    "url": "https://example.test/ev",
                    "summary": "特征值的定义与求法。",
                }
            ],
            timeout_seconds=2.0,
        )
    )
    bodies["fallback_web"] = _last_body()
    return bodies


def _run_fill_blank_body() -> dict[str, bytes]:
    body = {
        "model": JEV_MODEL,
        "state": "data_note\nquestion",
        "questions": fill_blank_jev.route_questions_spec(1),
    }
    client = fill_blank_jev.default_client()
    assert client is not None
    asyncio.run(client(body))
    return {"fill_blank": _last_body()}


def test_jev_request_bodies_match_the_captured_goldens() -> None:
    bodies: dict[str, bytes] = {}
    for factory in (_run_judge_bodies, _run_web_bodies, _run_fill_blank_body):
        bodies.update(factory())

    if os.environ.get("UPDATE_JEV_GOLDEN") == "1":
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        for key, body in bodies.items():
            (GOLDEN_DIR / f"{key}.json").write_bytes(body)
        pytest.skip("JEV goldens regenerated")

    expected = {path.stem for path in GOLDEN_DIR.glob("*.json")}
    assert expected == set(bodies), "golden case list drifted"
    for key, body in bodies.items():
        assert body == (GOLDEN_DIR / f"{key}.json").read_bytes(), key
