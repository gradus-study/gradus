"""Pinned generation profiles, and the length of text a yes/no judge call sends."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx

REGISTRY = Path(__file__).resolve().parents[2] / "plugin" / "runtime" / "model_registry.json"

# (effort, temperature, max_tokens) of every generation profile (pinned product values).
# The four writer profiles use minimal: on staging it cut hidden reasoning from 11k–15k to 1k–2.4k tokens
# with better quality in user evaluation. Planner profiles stay high.
PROFILES = {
    "gen_planner": ("high", 0.2, 16000),
    "gen_cs": ("minimal", 0.5, 20000),
    "gen_med": ("minimal", 0.4, 20000),
    "gen_reason": ("minimal", 0.5, 20000),
    "gen_math": ("minimal", 0.4, 20000),
    "gen_viz": ("low", 0.2, 8000),
}


def test_generation_profiles_match_pinned_values() -> None:
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    gen = {name: value for name, value in data["generation"].items() if name != "_comment"}
    assert {name: (p["effort"], p["temperature"], p["max_tokens"]) for name, p in gen.items()} == PROFILES
    assert data["version"] == "gomodel-20261005"


def test_a_judge_call_sends_at_most_4000_characters() -> None:
    judge = importlib.import_module("plugin.tm.infra.judge")
    bodies = []

    def answer(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"answers": {"m0": {"noul": 0.01}}})

    client = judge.JevClient(None, valves=SimpleNamespace(openrouter_api_key="test-key"),
                             transport=httpx.MockTransport(answer))
    text = "甲" * 5000 + "胶体粒子带电荷。"
    client.score(text, {"m0": {"type": "noul", "instructions": "Does the text say so?"}})
    assert [body["state"] for body in bodies] == [text[:4000]]
