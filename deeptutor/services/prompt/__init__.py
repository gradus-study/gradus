# Modified by the Gradus project, 2026.
"""
Prompt Service
==============

Unified prompt management for all DeepTutor modules.

Usage:
    from deeptutor.services.prompt import get_prompt_manager, PromptManager

    # Get singleton manager
    pm = get_prompt_manager()

    # Load prompts for an agent
    prompts = pm.load_prompts("chat", "agentic_chat", language="en")

    # Get specific prompt
    system_prompt = pm.get_prompt(prompts, "loop", "system")
"""

from .language import (
    append_language_directive,
    is_chinese,
    language_directive,
    language_label,
    normalize_language,
)
from .lookup import prompt_text
from .manager import PromptManager, PromptPackError, get_prompt_manager

__all__ = [
    "PromptManager",
    "PromptPackError",
    "append_language_directive",
    "get_prompt_manager",
    "is_chinese",
    "language_directive",
    "language_label",
    "normalize_language",
    "prompt_text",
]
