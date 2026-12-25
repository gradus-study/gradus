"""A message that leaves the course path out goes to the course its conversation belongs to now.

It is filed, moved and taken out through the REST API, which tells an open page nothing. The message
is read as the WebSocket reads it, where a field that was left out differs from an empty one.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from deeptutor.api.contracts.turn_protocol import StartTurnCommand
from deeptutor.learning.course_binding import CourseBindingService
from tests.acceptance.course_identity.harness import CourseEnv, TurnResult, build_env

pytestmark = pytest.mark.asyncio


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CourseEnv]:
    built = build_env(monkeypatch, tmp_path)
    monkeypatch.setattr(CourseBindingService, "session_store_provider", lambda: built.turns.store)
    yield built


async def _ask(
    env: CourseEnv, session_id: str | None, content: str, mode: str = "study", **fields: Any
) -> TurnResult:
    wire = env.turns.payload(
        session_id,
        content,
        type="start_turn",
        protocol_version="8.0",
        mastery_session_mode=mode,
        capability="mastery_path" if mode == "outline" else "tm_mastery",
        **fields,
    )
    payload = StartTurnCommand.model_validate(wire).to_payload()
    for name in ("type", "protocol_version"):
        payload.pop(name)
    session, turn = await env.turns.runtime.start_turn(payload)
    await env.turns.drain(turn["id"])
    return env.turns.result(session["id"], turn["id"])


def _path(turn: TurnResult) -> str:
    assert turn.context is not None, "the turn was refused"
    return str(turn.context.metadata.get("mastery_path_id") or "")


@pytest.mark.parametrize("mode", ["study", "outline"])
async def test_the_path_follows_the_course(env: CourseEnv, mode: str) -> None:
    algebra = await env.create_course("线性代数", "math")
    signals = await env.create_course("信号与系统", "engineering")
    env.jev.probs = {}
    first = await _ask(env, None, "你好")
    sid = first.session_id
    assert _path(first) == ""

    for course in (algebra, signals):
        filed = await env.api.put(
            f"/api/courses/sessions/{sid}",
            json={
                "course_id": course["course_id"],
                "mode": "resolve" if course is algebra else "correct",
            },
        )
        assert filed.status_code == 200, filed.text
        assert _path(await _ask(env, sid, "继续", mode)) == course["path_id"]

    removed = await env.api.post(f"/api/courses/sessions/{sid}/unbind")
    assert removed.status_code == 200, removed.text
    later = _path(await _ask(env, sid, "再继续", mode))
    assert later not in (algebra["path_id"], signals["path_id"])


@pytest.mark.parametrize(
    ("mode", "later"), [("study", ["study", "outline", "review"]), ("outline", ["outline"])]
)
async def test_the_path_named_at_the_start_stays(
    env: CourseEnv, mode: str, later: list[str]
) -> None:
    course = await env.create_course("线性代数", "math")
    first = await _ask(env, None, "你好", mode, mastery_path_id=course["path_id"])
    assert _path(first) == course["path_id"]
    for next_mode in later:
        assert _path(await _ask(env, first.session_id, "继续", next_mode)) == course["path_id"]
