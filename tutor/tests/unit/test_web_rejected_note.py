"""A rejected web fallback is flagged instead of leaving stale KB text unmarked."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tm.services.bridge import (
    DEGRADED_NOTE,
    WEB_UNVERIFIED_NOTE,
    BridgeRetrievalFlow,
    TopKPolicy,
)


from test_tm_bridge import _row


def _outcome(levels: Any, final: str = "kb_degraded"):
    notes = _notes(levels) if final == "kb_degraded" else []
    payload = {
        "query": "q",
        "requested_top_k": 10,
        "returned_count": 1,
        "sources": [_row(1)],
        "outcome": "weak" if final == "kb_degraded" else "results",
        "reason_code": "low_match" if final == "kb_degraded" else "retrieved",
        "notes": notes,
    }

    class Port:
        kb_names = ["kb"]

        async def search(self, **kwargs: Any) -> dict[str, Any]:
            return payload

    async def emit(text: str) -> None:
        return None

    flow = BridgeRetrievalFlow(Port(), TopKPolicy, emit, lambda *a, **k: None)
    return asyncio.run(flow.retrieve(query="q"))


def _web(status: str, reason: str = "x") -> dict[str, Any]:
    return {"level": "web", "status": status, "reason": reason}


def _notes(levels):
    """Project test scenarios into the provider's factual v2 notes."""
    return [
        f"Web supplement failed: {r['reason']}; KB outcome and candidates retained."
        for r in (levels if isinstance(levels, list) else [])
        if isinstance(r, dict) and r.get("level") == "web"
        and r.get("status") in {"rejected", "no_results", "error"}
    ]


@pytest.mark.parametrize(
    "status,reason",
    [("rejected", "low_confidence"), ("rejected", "no_results"), ("error", "timeout")],
)
def test_unaccepted_web_level_adds_the_note(status, reason):
    out = _outcome([_web(status, reason)])
    assert DEGRADED_NOTE in out.note
    assert WEB_UNVERIFIED_NOTE in out.note


@pytest.mark.parametrize(
    "levels",
    [
        [_web("accepted", "qualified")],
        [_web("skipped", "scope")],
        [{"level": "tree", "status": "rejected", "reason": "low_confidence"}],
        [],
        ...,
    ],
)
def test_no_attempted_web_level_keeps_only_the_degraded_note(levels):
    out = _outcome(levels)
    assert DEGRADED_NOTE in out.note
    assert WEB_UNVERIFIED_NOTE not in out.note


@pytest.mark.parametrize(
    "levels", ["web", 7, None, {"level": "web"}, ["web"], [None, 3], [{"level": "web"}]]
)
def test_malformed_levels_do_not_crash_or_add_a_note(levels):
    out = _outcome(levels)
    assert WEB_UNVERIFIED_NOTE not in out.note


def test_non_degraded_final_never_gets_the_note():
    out = _outcome([_web("rejected", "low_confidence")], final="kb")
    assert WEB_UNVERIFIED_NOTE not in out.note
