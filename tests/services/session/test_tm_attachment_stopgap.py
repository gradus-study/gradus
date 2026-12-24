"""Attachments of earlier turns on real executor turns (course identity harness, fake orchestrator, no network).

The orchestrator seam captures the ``UnifiedContext`` each turn actually received, so these
tests observe what the executor hands the capability: learning turns keep only this turn's
attachments and never paste extracted text, while normal chat keeps re-attaching prior images.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, build_env, is_done
from tests.acceptance.learning_data.harness import bound_turn

pytestmark = pytest.mark.asyncio

_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
_SECRET_TEXT = "SECRET-DOCUMENT-TEXT"


def _image_record() -> dict[str, Any]:
    return {
        "type": "image",
        "id": "att-img-1",
        "filename": "photo.png",
        "mime_type": "image/png",
        "base64": _PNG_B64,
    }


def _text_record() -> dict[str, Any]:
    return {
        "type": "file",
        "id": "att-doc-1",
        "filename": "notes.txt",
        "mime_type": "text/plain",
        "base64": base64.b64encode(_SECRET_TEXT.encode()).decode(),
    }


def _event_values(events: list[Any]) -> list[str]:
    return [getattr(event.type, "value", str(event.type)) for event in events]


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CourseEnv:
    return build_env(monkeypatch, tmp_path)


async def test_learning_turn_with_attachments_completes_without_pasting(course_env: CourseEnv):
    env = course_env
    bound = await bound_turn(env)
    result = await env.turns.send(
        bound["session_id"], "继续", attachments=[_image_record(), _text_record()]
    )

    values = _event_values(result.events)
    assert "error" not in values, values
    assert any(is_done(event) for event in result.events)

    context = result.context
    assert context is not None
    assert [a.filename for a in context.attachments] == ["photo.png", "notes.txt"]
    assert _SECRET_TEXT not in context.user_message
    assert "[Attached Documents]" not in context.user_message


async def test_second_learning_turn_carries_no_prior_attachments(course_env: CourseEnv):
    env = course_env
    bound = await bound_turn(env)
    await env.turns.send(bound["session_id"], "看这张图", attachments=[_image_record()])
    second = await env.turns.send(bound["session_id"], "继续")

    assert second.context is not None
    assert second.context.attachments == []
    assert "error" not in _event_values(second.events)


async def test_chat_turn_still_reattaches_prior_images(course_env: CourseEnv):
    """#1438 behaviour is intentional for normal chat and must not change."""
    env = course_env
    bound = await bound_turn(env)
    first = await env.turns.send(
        bound["session_id"],
        "看这张图",
        capability="chat",
        workspace_mode="",
        attachments=[_image_record()],
    )
    assert first.context is not None
    assert [a.filename for a in first.context.attachments] == ["photo.png"]

    second = await env.turns.send(
        bound["session_id"], "再讲讲", capability="chat", workspace_mode=""
    )
    assert second.context is not None
    reattached = second.context.attachments
    assert [a.filename for a in reattached] == ["photo.png"]
    assert reattached[0].type == "image"
    assert reattached[0].url
