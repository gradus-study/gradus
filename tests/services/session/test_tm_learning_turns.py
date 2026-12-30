"""Learning events on real teaching turns (course identity harness, fake orchestrator, no network).

Covers what tests/acceptance/learning_data only sees through fixture rows: the DT-produced ``attempt_graded`` /
``tm_attempt_meta`` of a real card grade, ``card_skipped``, the per-conversation lease, and the
client accepting ``learning_event`` only after the declaration.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, build_env, rows
from tests.acceptance.learning_data.harness import bound_turn

pytestmark = pytest.mark.asyncio


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CourseEnv:
    return build_env(monkeypatch, tmp_path)








async def test_two_concurrent_sends_in_one_conversation_are_admitted_one_at_a_time(
    course_env: CourseEnv,
):
    """The session admits one turn per conversation; no academic lease is taken."""
    env = course_env
    bound = await bound_turn(env)
    env.turns.gate = asyncio.Event()
    try:
        outcomes = await asyncio.gather(
            env.turns.start(bound["session_id"], "问题 A"),
            env.turns.start(bound["session_id"], "问题 B"),
            return_exceptions=True,
        )
        admitted = [o for o in outcomes if not isinstance(o, BaseException)]
        assert len(admitted) == 1, outcomes
        assert rows(env.db_path, "SELECT * FROM mastery_path_leases") == []
    finally:
        env.turns.gate.set()
    await env.turns.drain(admitted[0][1])


async def test_client_accepts_learning_event_only_when_declared():
    from deeptutor.adapters.tm_service.client import TmServiceClient
    from deeptutor.adapters.tm_service.config import TmServiceSettings
    from deeptutor.adapters.tm_service.errors import TmServiceError

    line = json.dumps({"type": "learning_event", "data": {"seq": 0}}).encode("utf-8")
    settings = TmServiceSettings(url="http://127.0.0.1:1/", token="t" * 32)
    with pytest.raises(TmServiceError):
        TmServiceClient(settings)._parse_line(line, event_count=0, max_events=10, partial_response=False)
    declared = TmServiceClient(settings, extra_event_types=frozenset({"learning_event"}))
    assert declared._parse_line(line, event_count=0, max_events=10, partial_response=False)["type"] == "learning_event"
