# MIT-licensed project file (not derived from DeepTutor sources).
"""Accessor for the library_search prompt pack.

``PromptManager`` owns the YAML parse, language fallback and cache. This class
only names the pack, renders ``{name}`` placeholders and hands a section to the
class that builds one model call; it is not a second loader.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deeptutor.services.jev.prompt_pack import JevPrompts
from deeptutor.services.prompt import get_prompt_manager


class LibrarySearchPrompts:
    """The pack beside this package, one key per model call."""

    DIRECTORY = Path(__file__).with_name("prompts")
    LANGUAGE = "en"
    SHARED = "jev_shared"

    @classmethod
    def pack(cls) -> dict[str, Any]:
        return get_prompt_manager().load_module_prompts(cls.DIRECTORY, cls.LANGUAGE)

    @classmethod
    def section(cls, name: str) -> dict[str, Any]:
        value = cls.pack().get(name)
        if not isinstance(value, dict):
            raise KeyError(f"library_search prompt pack has no section {name!r}")
        return value

    @classmethod
    def mapping(cls, section: str, key: str) -> dict[str, Any]:
        """A required nested mapping (for example one call's criteria table)."""
        value = cls.section(section).get(key)
        if not isinstance(value, dict):
            raise KeyError(f"library_search prompt pack {section}.{key} must be a mapping")
        return value

    @classmethod
    def text(cls, section: str, key: str) -> str:
        value = cls.section(section).get(key)
        if not isinstance(value, str) or not value:
            raise KeyError(f"library_search prompt pack {section}.{key} must be a non-empty string")
        return value

    @classmethod
    def optional_text(cls, section: str, key: str) -> str:
        """Return a stripped optional prompt string, or ``""`` when absent or empty."""
        value = cls.section(section).get(key)
        if not isinstance(value, str):
            return ""
        return value.strip()

    @classmethod
    def item_text(cls, mapping: dict[str, Any], key: str, where: str) -> str:
        """A required string inside a nested mapping, with the missing path in the error."""
        value = mapping.get(key)
        if not isinstance(value, str) or not value:
            raise KeyError(f"library_search prompt pack {where}.{key} must be a non-empty string")
        return value

    @classmethod
    def render(cls, template: str, **values: Any) -> str:
        """Fill ``{name}`` placeholders only.

        JSON bodies in the prompts contain braces that are not placeholders
        (``{"queries": [...]}``); ``str.format`` would read them as fields.
        """
        return get_prompt_manager().render(template, **values)

    state_notice = JevPrompts.state_notice
    state_budget = JevPrompts.state_budget
    with_state_notice = JevPrompts.with_state_notice

    @classmethod
    def candidate_header(cls) -> dict[str, Any]:
        """The goal / intent / types / candidate label block shared by three callers."""
        return cls.mapping(cls.SHARED, "candidate_header")


__all__ = ["LibrarySearchPrompts"]
