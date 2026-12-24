# Modified by the Gradus project, 2026.
"""Chat retains the product identity."""

from __future__ import annotations


from deeptutor.agents.loop.prompt_blocks import ChatPromptAssembler
from deeptutor.core.context import UnifiedContext

PROMPTS = {
    "general": "You are DeepTutor, an interactive tutor.",
    "runtime_policy": "policy",
    "loop": {"system": "loop"},
}


def _general_block(context: UnifiedContext) -> str:
    assembler = ChatPromptAssembler(prompts=PROMPTS, language="en")
    blocks = assembler.blocks(context=context, tool_manifest="- none")
    return next(b.content for b in blocks if b.name == "general")


def test_chat_turn_keeps_product_identity():
    content = _general_block(UnifiedContext(user_message="hi"))
    assert content == "You are DeepTutor, an interactive tutor."


def test_blank_identity_falls_back_to_product():
    context = UnifiedContext(
        user_message="hi",
        metadata={"agent_identity": {"name": "  "}},
    )
    assert _general_block(context) == "You are DeepTutor, an interactive tutor."
