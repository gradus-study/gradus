# MIT-licensed project file (not derived from DeepTutor sources).
"""A turn's history is its own branch, also when the first question was replaced.

Real session store, turn executor and history builders; the orchestrator records what the model
would be given, and in learning mode a stub records what the tutor service is sent.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.capabilities.mastery.memory import MasteryContextBuilder
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.session.context_builder import ContextBuilder
from deeptutor.services.session.source_inventory import _load_history_session
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.adapters.tm_service_stub import TmServiceStub
from tests.services.session.test_earlier_files_of_ordinary_turns import CONFIG
from tests.services.session.test_tm_turn_attachments import (
    configure_tm_env,
)
from tests.services.session.test_tm_turn_attachments import (
    env as env,
)

pytestmark = pytest.mark.asyncio

MODES = {**CONFIG, "tm_mastery": {"workspace_mode": "mastery_path"}}


class Talk:
    """A conversation whose answers name their question."""

    def __init__(self, turns: Any, capability: str, stub: TmServiceStub) -> None:
        self.turns, self.capability, self.stub = turns, capability, stub
        self.sid: str | None = None

    async def ask(self, text: str, **extra: Any) -> list[str]:
        """The texts of the history this turn is given; its own question is checked apart."""
        fields = {
            "capability": self.capability,
            "workspace_mode": "",
            **MODES[self.capability],
            **extra,
        }
        result = await self.turns.send(self.sid, text, **fields)
        assert not [e.content for e in result.events if e.type.value == "error"]
        self.sid = result.session_id
        return self.history(result.turn_id, text)

    def history(self, turn_id: str, question: str) -> list[str]:
        if self.capability == "tm_mastery":
            [body] = [r.body for r in self.stub.snapshot() if r.body.get("turn_id") == turn_id]
            *history, last = body["messages"]
            assert last == {"role": "user", "content": question}
        else:
            context = self.turns.contexts[turn_id]
            history = context.conversation_history
            assert question in context.user_message
        # The two answering stubs word their answers differently.
        return [m["content"] if m["role"] == "user" else "答" for m in history]

    async def rows(self) -> list[dict[str, Any]]:
        return await self.turns.store.get_messages(self.sid)

    async def edit(self, index: int, text: str) -> list[str]:
        """Replace the question at this place among all saved questions."""
        question = [m for m in await self.rows() if m["role"] == "user"][index]
        return await self.ask(
            text,
            parent_message_id=question["parent_message_id"],
            edited_message_id=question["id"],
            newest_seen_message_id=10**9,
        )


@pytest.fixture
def talk(env: Any, capability: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Talk]:  # noqa: F811
    contexts = env.turns.contexts
    config = SimpleNamespace(
        model="synthetic", binding="openai", context_window=128_000, max_tokens=4096
    )
    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: config)
    # The course harness replaces both history builders.
    monkeypatch.setattr("deeptutor.services.session.context_builder.ContextBuilder", ContextBuilder)
    monkeypatch.setattr(
        "deeptutor.services.session.turns.context_assembler.TurnContextAssembler"
        "._create_context_builder",
        lambda self, *, tutoring=False: (MasteryContextBuilder if tutoring else ContextBuilder)(
            self.store
        ),
    )

    class Orchestrator:
        async def handle(self, context: Any) -> Any:
            contexts[context.runtime.turn_id] = context
            yield StreamEvent(type=StreamEventType.CONTENT, source="chat", content="已回答")
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    if capability != "tm_mastery":
        monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", Orchestrator)
    with TmServiceStub() as stub:
        configure_tm_env(monkeypatch, stub.url)
        yield Talk(env.turns, capability, stub)


@pytest.mark.parametrize("capability", MODES)
async def test_a_replaced_first_question_leaves_no_history(talk: Talk) -> None:
    assert await talk.ask("旧问") == []
    assert await talk.ask("旧的追问") == ["旧问", "答"]
    assert await talk.edit(0, "新问") == []
    # Replaced once more: neither earlier version counts.
    assert await talk.edit(-1, "更新的问") == []

    # The page names the message it continues.
    last = (await talk.rows())[-1]["id"]
    assert await talk.ask("接着问", parent_message_id=last) == ["更新的问", "答"]
    # An older page names nothing and continues the newest version.
    assert await talk.ask("再问") == ["更新的问", "答", "接着问", "答"]


@pytest.mark.parametrize("capability", MODES)
async def test_a_replaced_later_question_keeps_what_came_before(talk: Talk) -> None:
    await talk.ask("第一问")
    await talk.ask("旧的第二问")
    await talk.ask("旧的第三问")
    assert await talk.edit(1, "新的第二问") == ["第一问", "答"]
    assert await talk.ask("第三问") == ["第一问", "答", "新的第二问", "答"]


@pytest.mark.parametrize("named", [True, False], ids=["page", "older-page"])
@pytest.mark.parametrize("capability", MODES)
async def test_the_first_answer_of_the_new_version_can_be_regenerated(
    talk: Talk, named: bool
) -> None:
    await talk.ask("旧问")
    await talk.edit(0, "新问")
    last = (await talk.rows())[-1]["id"] if named else None
    _session, again = await talk.turns.runtime.regenerate_last_turn(
        talk.sid, message_id=last, overrides=CONFIG.get(talk.capability)
    )
    await talk.turns.drain(again["id"])
    assert talk.history(again["id"], "新问") == []
    assert await talk.ask("接着问") == ["新问", "答"]


@pytest.mark.parametrize("capability", MODES)
async def test_a_summary_of_the_replaced_version_is_not_used(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    await talk.ask("旧问")
    await talk.ask("旧的追问")
    answer = (await talk.rows())[1]["id"]
    await talk.turns.store.update_summary(talk.sid, "旧问的摘要", answer)
    assert await talk.edit(0, "新问") == []
    assert await talk.ask("接着问") == ["新问", "答"]


@pytest.mark.parametrize("capability", ["chat"])
async def test_the_context_of_a_quiz_question_survives_an_edit(talk: Talk) -> None:
    """It is saved once, as the first message, and holds for every version of the question."""

    def about(history: list[str]) -> list[str]:
        *_, context = talk.turns.contexts.values()
        [first] = context.runtime.model_history
        assert first["role"] == "system"
        assert "二加二等于几？" in first["content"]
        return history

    assert about(await talk.ask("为什么？", parent_message_id=None, **QUIZ)) == []
    assert about(await talk.edit(0, "怎么算？")) == []
    rows = await talk.rows()
    assert [m["role"] for m in rows].count("system") == 1


QUIZ = {"followup_question_context": {"question": "二加二等于几？", "question_id": "q1"}}


@pytest.mark.parametrize("start", ["quiz", "import"])
@pytest.mark.parametrize("capability", MODES)
async def test_a_conversation_that_starts_with_a_hidden_row_goes_on(talk: Talk, start: str) -> None:
    """The page never shows the first row, so the first question hangs below an unknown one."""
    if start == "quiz":
        assert await talk.ask("第一问", **QUIZ) == []
    else:
        talk.sid = "imported_1"
        rows = [("system", "你是助手。"), ("user", "第一问"), ("assistant", "已回答")]
        await talk.turns.store.import_session(
            talk.sid, "旧对话", 1.0, 1.0, None, [{"role": r, "content": c} for r, c in rows]
        )
    assert [m["role"] for m in await talk.rows()] == ["system", "user", "assistant"]
    expected = ["第一问", "答"]
    for question in ("第二问", "第三问", "第四问"):
        last = (await talk.rows())[-1]["id"]
        assert await talk.ask(question, parent_message_id=last) == expected
        assert (await talk.rows())[-2]["parent_message_id"] == last
        expected += [question, "答"]

    # A page that missed the last two turns still joins the newest one.
    stale = (await talk.rows())[4]["id"]
    assert await talk.ask("第五问", parent_message_id=stale) == expected
    assert await talk.edit(0, "改过的第一问") == []
    assert await talk.ask("再问") == ["改过的第一问", "答"]


@pytest.mark.parametrize("capability", ["chat", "tm_mastery"])
async def test_changes_below_a_hidden_first_row_keep_the_rest(talk: Talk) -> None:
    """Regenerate, notice, deletion and an unknown parent, each followed by an ordinary send."""
    store = talk.turns.store

    async def go_on(text: str, parent: int | None = None) -> list[str]:
        return await talk.ask(text, parent_message_id=parent or (await talk.rows())[-1]["id"])

    await talk.ask("第一问", **QUIZ)
    last = (await talk.rows())[-1]["id"]
    _session, again = await talk.turns.runtime.regenerate_last_turn(talk.sid, message_id=last)
    await talk.turns.drain(again["id"])
    assert talk.history(again["id"], "第一问") == []
    assert await go_on("第二问", last) == ["第一问", "答"]  # That answer was replaced.

    store.append_notice_guarded(talk.sid, "已切换课程", {"notice": "course"})
    assert await go_on("第三问") == ["第一问", "答", "第二问", "答"]

    first = next(m["id"] for m in await talk.rows() if m["role"] == "user")
    assert (await store.delete_turn_by_message(talk.sid, first))["deleted"]
    assert await go_on("第四问", first) == ["第二问", "答", "第三问", "答"]
    assert len([m for m in await talk.rows() if m["parent_message_id"] is None]) == 1


@pytest.mark.parametrize("capability", MODES)
async def test_a_saved_tool_row_does_not_cut_the_history(talk: Talk) -> None:
    await talk.ask("第一问")
    await talk.turns.store.add_message(talk.sid, "tool", "工具结果")
    assert await talk.ask("第二问") == ["第一问", "答"]
    last = (await talk.rows())[-1]["id"]
    assert await talk.ask("第三问", parent_message_id=last) == ["第一问", "答", "第二问", "答"]


@pytest.mark.parametrize("capability", ["deep_research"])
@pytest.mark.parametrize("replaced", [True, False])
async def test_a_referenced_conversation_brings_only_the_summary_of_its_version(
    talk: Talk, monkeypatch: pytest.MonkeyPatch, replaced: bool
) -> None:
    from deeptutor.agents.notebook import NotebookAnalysisAgent

    summaries: list[str] = []

    async def analyze(_self: Any, *, records: list[dict[str, Any]], **_kwargs: Any) -> str:
        summaries.extend(record["summary"] for record in records)
        return "分析"

    monkeypatch.setattr(NotebookAnalysisAgent, "__init__", lambda self, **_kwargs: None)
    monkeypatch.setattr(NotebookAnalysisAgent, "analyze", analyze)
    await talk.ask("旧问")
    await talk.turns.store.update_summary(talk.sid, "旧问的摘要", (await talk.rows())[-1]["id"])
    if replaced:
        await talk.edit(0, "新问")
    source, talk.sid = talk.sid, None
    await talk.ask("比较一下", history_references=[source])
    [summary] = summaries
    assert ("旧问" in summary) is not replaced
    assert ("新问" in summary) is replaced


@pytest.mark.parametrize("capability", ["chat"])
async def test_a_reference_to_the_conversation_reads_its_newest_version(talk: Talk) -> None:
    await talk.ask("旧问")
    await talk.edit(0, "新问")
    text, _title = await _load_history_session(talk.turns.store, talk.sid)
    assert "新问" in text
    assert "旧问" not in text


async def test_the_title_comes_from_the_version_that_was_answered(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first question was replaced before anything had an answer."""
    from deeptutor.services.session.turn_runtime import TurnRuntimeManager

    store = SQLiteSessionStore(tmp_path / "chat.db")
    sid = (await store.create_session())["id"]
    await store.add_message(sid, "user", "旧问")
    question = await store.add_message(sid, "user", "新问", parent_message_id=None)
    await store.add_message(sid, "assistant", "新答", parent_message_id=question)
    prompts: list[str] = []

    async def stream(*, prompt: str, **_kwargs: Any) -> Any:
        prompts.append(prompt)
        yield "标题"

    monkeypatch.setattr("deeptutor.services.llm.stream", stream)
    runtime = TurnRuntimeManager(store)

    async def publish(*_args: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(runtime, "_publish_live_event", publish)
    await runtime._maybe_generate_session_title(
        execution=SimpleNamespace(turn_id="t"), session_id=sid, ui_language="zh"
    )
    [prompt] = prompts
    assert "新问" in prompt and "新答" in prompt
    assert "旧问" not in prompt
