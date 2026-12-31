# Modified by the Gradus project, 2026.
"""Guided-learning turns in the agent loop: teaching prose, quizzes, grading and feedback."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.capabilities.mastery import MASTERY_TOOL_NAMES
from deeptutor.core.context import UnifiedContext
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from tests._support.agent_loop import (  # noqa: F401 - fixtures
    _answer_text,
    _contents,
    _isolated_runtime,
    _llm_chunk,
    _Registry,
    _result,
    _run,
    _ScriptedChatClient,
    loop_libraries,
    no_sandbox,
    registered_test_tools,
)

pytestmark = pytest.mark.real_llm_resolver


class _MasteryCardRegistry(_Registry):
    def build_openai_schemas(self, enabled):
        schemas = super().build_openai_schemas(enabled)
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": "mastery_quiz",
                    "description": "Register a mastery quiz",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        )
        return schemas

    async def execute(self, name: str, **kwargs):
        if name == "mastery_quiz":
            self.executed.append({"name": name, "kwargs": kwargs})
            return ToolResult(
                content="[awaiting the learner's answer]",
                success=True,
                pause_for_user={"questions": [{"id": "q1", "prompt": "Which expression?"}]},
            )
        return await super().execute(name, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "plain_quiz",
    [
        (
            "Which expression builds a dictionary?\n\n"
            "- A. `{w: words.count(w) for w in words}`\n"
            "- B. `[w: words.count(w) for w in words]`\n"
            "- C. `{w for w in words}`\n"
            "- D. `(w: words.count(w) for w in words)`"
        ),
        (
            "请选择正确的字典推导式：\n\n"
            "- A. `{w: words.count(w) for w in words}`\n"
            "- B. `[w: words.count(w) for w in words]`\n"
            "- C. `{w for w in words}`\n"
            "- D. `(w: words.count(w) for w in words)`"
        ),
    ],
)
async def test_mastery_choice_explanation_is_not_redirected(
    plain_quiz: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Choice-shaped prose remains visible without forcing a registered card."""

    registry = _MasteryCardRegistry()
    client = _ScriptedChatClient(
        [
            [_llm_chunk(content=plain_quiz)],
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "quiz-1",
                            "name": "mastery_quiz",
                            "arguments": json.dumps(
                                {"pending_action": "resume", "resume_question_id": "card"}
                            ),
                        }
                    ]
                )
            ],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Continue",
            enabled_tools=["mastery_quiz"],
            metadata={"mastery_mode": True, "mastery_path_id": ""},
        ),
    )

    assert client.call_count == 1
    assert not registry.executed
    assert _result(events).metadata["completed"] is True
    assert _result(events).metadata["response"] == plain_quiz
    assert _answer_text(events) == plain_quiz


@pytest.mark.asyncio
async def test_choice_prose_does_not_trigger_repeated_model_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A choice-shaped reply must not be sent through an automatic retry."""
    plain_quiz = "Which value is correct?\n\nA. one\nB. two\nC. three\nD. four"
    client = _ScriptedChatClient(
        [[_llm_chunk(content=plain_quiz)], [_llm_chunk(content=plain_quiz)]]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Continue",
            enabled_tools=["ask_user"],
            metadata={"mastery_mode": True, "mastery_path_id": ""},
        ),
    )

    assert client.call_count == 1
    assert _answer_text(events) == plain_quiz
    assert not any(event.metadata.get("answer_visible") is False for event in events)
    assert _result(events).metadata["completed"] is True


@pytest.mark.asyncio
async def test_mastery_teaching_prose_streams_chunk_by_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A guarded surface still streams; it does not withhold the whole round.

    Buffering used to be switched on by the mere presence of a capability
    ``finish_instruction``, which is how mastery — whose guard fires only on an
    uncommon turn shape — lost streaming altogether: every round was withheld
    until it closed, so the learner watched a spinner and then received the
    answer in one piece. Buffering is now declared per capability, and mastery
    does not declare it.
    """
    pieces = ["先", "看", "这", "一", "步", "：", "分", "母", "不", "能", "为", "零"]
    client = _ScriptedChatClient([[_llm_chunk(content=piece) for piece in pieces]])
    pipeline = AgenticChatPipeline(language="zh")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="讲一下",
            metadata={"mastery_mode": True, "mastery_path_id": ""},
        ),
    )

    assert _contents(events) == pieces
    assert _answer_text(events) == "".join(pieces)


@pytest.mark.asyncio
async def test_mastery_labelled_teaching_examples_stay_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A labelled teaching list is not itself an assessment prompt."""
    registry = get_tool_registry()
    teaching = (
        "Here are container spellings to remember:\n\n"
        "- A. lists use brackets.\n"
        "- B. dictionaries answer key lookups with braces and a colon.\n"
        "- C. sets use braces without a colon."
    )
    client = _ScriptedChatClient([[_llm_chunk(content=teaching)]])
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)

    events = await _run(
        pipeline,
        UnifiedContext(
            session_id="s1",
            user_message="Teach me Python containers",
            metadata={"mastery_mode": True, "mastery_path_id": ""},
        ),
    )

    assert client.call_count == 1
    assert "".join(_contents(events)) == teaching
    assert _result(events).metadata["completed"] is True


def test_compose_enabled_tools_mounts_mastery_plugin_only_in_mastery_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    pipeline._deferred_loader = None
    pipeline._exec_enabled = False
    pipeline.registry = SimpleNamespace(
        get_enabled=lambda selected: [SimpleNamespace(name=n) for n in selected]
    )

    ordinary = UnifiedContext(user_message="hi")
    mastery = UnifiedContext(
        user_message="teach me",
        metadata={"mastery_mode": True, "mastery_path_id": "path-a"},
    )

    ordinary_tools = pipeline._compose_enabled_tools(ordinary)
    mastery_tools = pipeline._compose_enabled_tools(mastery)
    assert not set(MASTERY_TOOL_NAMES).intersection(ordinary_tools)
    assert set(MASTERY_TOOL_NAMES).issubset(mastery_tools)
    # Additive plugin surface: a mastery turn reuses chat's full built-in
    # surface (always-on defaults included) and just adds its owned tools.
    assert {"web_fetch", "github"}.issubset(mastery_tools)
    assert {"web_fetch", "github"}.issubset(ordinary_tools)


def test_augment_tool_kwargs_injects_mastery_path_id() -> None:
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    context = UnifiedContext(
        user_message="teach",
        metadata={"mastery_mode": True, "mastery_path_id": "book-1"},
    )

    augmented = pipeline._augment_tool_kwargs("mastery_status", {}, context)

    assert augmented["_mastery_path_id"] == "book-1"


@pytest.mark.asyncio
async def test_mastery_objection_preserves_option_by_option_explanation(monkeypatch):
    explanation = (
        "你的异议有道理，这道题的答案需要补充前提。\n"
        "A. 在原来的前提下成立。\nB. 在你提出的前提下也成立。\n"
        "C. 缺少条件，不能唯一确定。\nD. 不能直接排除。"
    )
    client = _ScriptedChatClient([[_llm_chunk(content=explanation)]])
    pipeline = AgenticChatPipeline(language="zh")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(
        session_id="objection",
        user_message="我认为 B 也对，为什么答案只有 A？请先解释，不要继续出题。",
        metadata={"mastery_mode": True, "mastery_path_id": ""},
    )
    context.extension("mastery")["quiz_awaiting_grade"] = True
    events = await _run(pipeline, context)
    assert client.call_count == 1
    assert _answer_text(events) == explanation
    assert _result(events).metadata["response"] == explanation
    assert _result(events).metadata["completed"] is True
    assert not any(e.metadata.get("answer_visible") is False for e in events)
