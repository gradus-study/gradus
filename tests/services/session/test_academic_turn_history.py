"""What later turns of a conversation still see after academic affairs answered in it.

Real session store, turn executor, history builder, orchestrator, capabilities and tools; the
model is scripted, and the turns of teaching go to the localhost tm-service stub.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.capabilities.academic.pipeline import AcademicLoopPipeline
from deeptutor.services.session.ports import adapt_session_store
from tests.agents.chat.test_agent_loop import _llm_chunk, _ScriptedChatClient
from tests.capabilities.test_academic_agent import _call, _model, _say  # noqa: F401 - a fixture
from tests.services.session.test_tm_turn_attachments import (  # noqa: F401 - fixtures
    Lesson,
    env,
    lesson,
    real_history,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("real_history")]

EARLIER = "什么是特征值？"
SAVED = "Shortened in this record only"


class Conversation:
    def __init__(self, lesson: Lesson, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
        self.lesson = lesson
        self.turns = lesson.turns
        self.monkeypatch = monkeypatch

    async def start(self, client: Any, text: str = "帮我整理成笔记") -> str:
        """Start a turn that teaching passes on to academic affairs."""
        if self.lesson.sid is None:
            await self.lesson.ask(EARLIER)
        self.monkeypatch.setattr(AcademicLoopPipeline, "_build_openai_client", lambda _: client)

        async def stream(_self, payload):
            yield {"type": "handoff", "data": {"request": "Make notes."}}
            ids = {key: payload[key] for key in ("session_id", "turn_id")}
            yield {"type": "done", "data": ids}

        with self.monkeypatch.context() as patch:
            patch.setattr(TmServiceClient, "stream", stream)
            _, turn_id = await self.turns.start(self.lesson.sid, text)
            # The stream is opened after the start returns.
            async with asyncio.timeout(10):
                while not client.calls:
                    await asyncio.sleep(0)
        return turn_id

    async def academic(self, *script: Any) -> tuple[Any, str]:
        client = _ScriptedChatClient(list(script))
        turn_id = await self.start(client)
        await self.turns.drain(turn_id)
        return client, turn_id

    async def teaching_sees(self) -> str:
        body = await self.lesson.ask("第二步为什么这样写？")
        return json.dumps(body["messages"], ensure_ascii=False)

    async def record(self) -> list[dict[str, Any]]:
        rows = await self.lesson.messages()
        [row] = [r for r in rows if (r.get("metadata") or {}).get("model_turn")]
        assert row["metadata"]["answered_by"] == "academic"
        return row["metadata"]["model_turn"]["messages"]

    async def status(self, turn_id: str) -> str:
        return (await self.turns.store.get_turn(turn_id))["status"]


@pytest.fixture
def talk(lesson: Lesson, monkeypatch: pytest.MonkeyPatch) -> Conversation:  # noqa: F811
    monkeypatch.setenv("TM_SERVICE_ACCEPT_HANDOFF", "true")
    reader = adapt_session_store(lesson.turns.store).reader
    monkeypatch.setattr("deeptutor.capabilities.academic.sent_files.session_reader", lambda: reader)
    monkeypatch.setattr(
        "deeptutor.capabilities.academic.export.tool.session_reader", lambda: reader
    )
    return Conversation(lesson, monkeypatch)


def _seen(client: Any) -> str:
    return json.dumps(client.calls[0]["messages"], ensure_ascii=False)


def _arguments(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        json.loads(call["function"]["arguments"])
        for message in messages
        for call in message.get("tool_calls") or []
    ]


def _prose(size: int) -> str:
    return "".join(f"第{index}条：特征向量的方向不变。\n" for index in range(size))[:size]


async def test_a_long_answer_of_the_student_stays_in_the_conversation(talk: Conversation) -> None:
    answer = _prose(900) + "最后一句：我最怕证明题。"
    client = _ScriptedChatClient(
        [
            _call(
                "ask_user",
                questions=[{"id": "q", "prompt": "你最想先补哪一块？", "options": ["甲", "乙"]}],
            ),
            _say("好的。"),
        ]
    )
    turn_id = await talk.start(client)
    await talk.turns.runtime.submit_user_reply(
        turn_id, answers=[{"questionId": "q", "text": answer}]
    )
    await talk.turns.drain(turn_id)
    assert await talk.status(turn_id) == "completed"
    later, _ = await talk.academic(_say("好的。"))
    assert "最后一句：我最怕证明题。" in _seen(later)


async def test_a_long_file_it_wrote_leaves_room_for_the_conversation(talk: Conversation) -> None:
    text = _prose(12_000)
    _, turn_id = await talk.academic(
        _call("write_file", path="notes.md", content=text), _say("笔记好了。")
    )
    assert await talk.status(turn_id) == "completed"

    messages = await talk.record()
    [kept] = _arguments(messages)
    assert kept["path"] == "notes.md"
    assert kept["content"].startswith(text[:100]) and len(kept["content"]) < 600
    assert SAVED in kept["content"] and "all 12000 characters" in kept["content"]
    path = json.loads(kept["content"].split("path=")[1].split(".]")[0])

    # A later turn has the conversation, and opens the whole file by the path in the note.
    later, _ = await talk.academic(_call("workspace_read", path=path), _say("它一共有很多条。"))
    assert EARLIER in _seen(later)
    [read] = [m["content"] for m in later.calls[1]["messages"] if m.get("content") == text]
    assert read == text
    assert EARLIER in await talk.teaching_sees()


async def test_a_long_edit_is_shortened_on_both_sides(talk: Conversation) -> None:
    old = _prose(3_000)
    new = old.replace("不变", "保持不变")

    class Edits(_ScriptedChatClient):
        """Edits the file by the path that the first result names."""

        def __init__(self) -> None:
            super().__init__([_call("write_file", "w", path="notes.md", content=old)])
            create = self.chat.completions.create

            async def scripted(**kwargs: Any) -> Any:
                if self.call_count == 1:
                    path = kwargs["messages"][-1]["content"].split(" bytes to ")[1]
                    self._script = [
                        _call("edit_file", "e", path=path, old_text=old, new_text=new),
                        _say("好了。"),
                    ]
                return await create(**kwargs)

            self.chat.completions.create = scripted

    turn_id = await talk.start(Edits())
    await talk.turns.drain(turn_id)
    _, edit = _arguments(await talk.record())
    assert edit["old_text"].startswith(old[:100]) and "were replaced" in edit["old_text"]
    assert edit["new_text"].startswith(new[:100]) and "workspace_read" in edit["new_text"]
    assert len(json.dumps(edit, ensure_ascii=False)) < 1_500


async def test_a_file_that_was_not_saved_keeps_its_text(talk: Conversation) -> None:
    text = _prose(2_000)
    await talk.academic(_call("write_file", path="../../up.md", content=text), _say("没有写成。"))
    [kept] = _arguments(await talk.record())
    assert kept["content"] == text


async def test_a_file_that_is_gone_keeps_its_text(
    talk: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.session.workspace_runtime import WorkspaceError
    from deeptutor.services.session.workspace_runtime import ContentWorkspaceService

    def gone(*_args: Any, **_kwargs: Any) -> None:
        raise WorkspaceError("The requested workspace path is not a file.")

    monkeypatch.setattr(ContentWorkspaceService, "read_text", gone)
    text = _prose(2_000)
    await talk.academic(_call("write_file", path="notes.md", content=text), _say("好了。"))
    [kept] = _arguments(await talk.record())
    assert kept["content"] == text


async def test_teaching_keeps_the_conversation_after_a_stopped_turn(talk: Conversation) -> None:
    client = _ScriptedChatClient([_call("write_file", path="notes.md", content=_prose(12_000))])
    create, waiting = client.chat.completions.create, asyncio.Event()

    async def hang_after_the_file(**kwargs: Any) -> Any:
        if client.call_count:
            waiting.set()
            await asyncio.Event().wait()
        return await create(**kwargs)

    client.chat.completions.create = hang_after_the_file
    turn_id = await talk.start(client)
    await asyncio.wait_for(waiting.wait(), 10)
    assert await talk.turns.runtime.cancel_turn(turn_id)
    async with asyncio.timeout(10):
        while await talk.status(turn_id) != "cancelled":
            await asyncio.sleep(0)
    assert SAVED in json.dumps(await talk.record())
    assert EARLIER in await talk.teaching_sees()


@pytest.mark.parametrize(
    "ending",
    [
        # Every call beyond the script fails.
        pytest.param([], id="the model fails"),
        pytest.param([[_llm_chunk(content="", finish_reason="stop")]] * 5, id="it says nothing"),
    ],
)
async def test_teaching_keeps_the_conversation_after_a_failed_turn(
    talk: Conversation, ending: list[Any]
) -> None:
    _, turn_id = await talk.academic(
        _call("write_file", path="notes.md", content=_prose(12_000)), *ending
    )
    assert await talk.status(turn_id) == "failed"
    assert EARLIER in await talk.teaching_sees()


async def test_an_export_takes_the_answer_before_the_message_also_when_written_again(
    talk: Conversation,
) -> None:
    def results(client: Any) -> list[str]:
        return [m["content"] for m in client.calls[-1]["messages"] if m["role"] == "tool"]

    def script() -> list[Any]:
        return [
            _call("export_document", answer=1),
            _call("export_document", answer=2),
            _say("好。"),
        ]

    client, turn_id = await talk.academic(*script())
    assert await talk.status(turn_id) == "completed"
    [last, none] = results(client)
    [answer] = [m["content"] for m in await talk.lesson.messages() if m["role"] == "assistant"][:1]
    assert answer[:8] in last and "there is 1 to 1" in none

    again = _ScriptedChatClient(script())
    with talk.monkeypatch.context() as patch:

        async def stream(_self: Any, payload: Any) -> Any:
            yield {"type": "handoff", "data": {"request": "Export it."}}
            yield {"type": "done", "data": {k: payload[k] for k in ("session_id", "turn_id")}}

        patch.setattr(TmServiceClient, "stream", stream)
        patch.setattr(AcademicLoopPipeline, "_build_openai_client", lambda _: again)
        _, turn = await talk.turns.runtime.regenerate_last_turn(talk.lesson.sid)
        await talk.turns.drain(turn["id"])
    # The answer that is being replaced is not an earlier one.
    assert [text.split("\n")[0].split(" from ")[-1] for text in results(again)] == [
        text.split("\n")[0].split(" from ")[-1] for text in results(client)
    ]
