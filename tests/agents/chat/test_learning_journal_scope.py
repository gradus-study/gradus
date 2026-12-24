"""No turn carries the removed upstream learning journal.

The journal duplicated academic affairs' student record, and its tools
(``learning_status`` / ``learning_update``) were always-on for every turn,
so the general agent read and wrote a student record. These
run the real pipelines' tool composition and prompt assembly for a
normal-mode and a learning-mode turn.
"""

from __future__ import annotations

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.capabilities.mastery.loop import NATIVE_LOOP_FLAG
from deeptutor.capabilities.mastery.pipeline import MasteryLoopPipeline
from deeptutor.capabilities.mastery.tools import MASTERY_TOOL_NAMES
from deeptutor.core.context import UnifiedContext

JOURNAL_TOOLS = ("learning_status", "learning_update")


@pytest.fixture(autouse=True)
def _plain_chat_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    # Setup's first-run offer joins a turn when the install has a blocking gap;
    # keep the surface independent of the machine's settings.
    monkeypatch.setattr("deeptutor.capabilities.setup.binding._intro_pending", lambda _c: False)


def _normal_turn():
    # Asking for the tools by name must not mount them either.
    return AgenticChatPipeline(language="en"), UnifiedContext(
        user_message="继续上次那个", metadata={}, enabled_tools=list(JOURNAL_TOOLS)
    )


def _learning_turn():
    return MasteryLoopPipeline(language="en"), UnifiedContext(
        user_message="继续上次那个",
        metadata={"mastery_mode": True, "mastery_path_id": "p1", NATIVE_LOOP_FLAG: True},
    )


@pytest.mark.parametrize("turn", [_normal_turn, _learning_turn], ids=["normal", "learning"])
def test_turn_mounts_no_journal_tool_and_assembles_no_journal_block(turn) -> None:
    pipeline, context = turn()

    tools = pipeline._compose_enabled_tools(context)
    prompt = pipeline._build_system_prompt(tools, context)

    assert "ask_user" in tools  # the real surface was composed
    assert not set(JOURNAL_TOOLS) & set(tools)
    block_names = {block.name for block in pipeline._last_prompt_blocks}
    assert "learning_journal" not in block_names | set(pipeline._runtime_snapshots)
    assert "learning_journal" not in prompt
    for name in JOURNAL_TOOLS:
        assert name not in prompt


def test_learning_turn_keeps_the_tutoring_tools() -> None:
    pipeline, context = _learning_turn()

    assert set(MASTERY_TOOL_NAMES) & set(pipeline._compose_enabled_tools(context))


def test_journal_tools_are_gone_from_registry_and_builtin_config() -> None:
    from deeptutor.runtime.registry.tool_registry import get_tool_registry
    from deeptutor.tools.builtin import CONFIGURABLE_BUILTIN_TOOL_NAMES

    registry = get_tool_registry()

    for name in JOURNAL_TOOLS:
        assert registry.get(name) is None
        assert name not in CONFIGURABLE_BUILTIN_TOOL_NAMES
