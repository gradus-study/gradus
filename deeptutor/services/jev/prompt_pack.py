"""Shared JEV state preparation backed by the prompt manager's lazy YAML loader."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from deeptutor.services.prompt import get_prompt_manager


class JevPrompts:
    """Transport-wide prompt text; caller-specific questions stay with their context."""

    DIRECTORY = Path(__file__).with_name("prompts")

    @classmethod
    def state_notice(cls) -> str:
        pack = get_prompt_manager().load_module_prompts(cls.DIRECTORY, "en")
        notice = pack.get("state_notice")
        if not isinstance(notice, str) or not notice:
            raise KeyError("JEV prompt pack state_notice must be a non-empty string")
        return notice

    @classmethod
    def state_budget(cls, total: int = 4000) -> int:
        """Room left for builder text after the transport adds the notice."""
        return int(total) - len(cls.state_notice()) - 1

    @classmethod
    def with_state_notice(cls, body: Mapping[str, Any]) -> dict[str, Any]:
        """Prepend the notice once without mutating the caller's mapping."""
        prepared = dict(body)
        state = prepared.get("state")
        if not isinstance(state, str):
            return prepared
        notice = cls.state_notice()
        if not state.startswith(notice):
            prepared["state"] = f"{notice}\n{state}" if state else notice
        return prepared
