# Modified by the Gradus project, 2026.
"""Mastery Path LLM prompt templates.

The prompt text lives in ``deeptutor/learning/prompts/{en,zh}.yaml`` so the
capability and API can follow the active UI language. The module-level
constants below are read from the Chinese pack at import time for older
tests/imports that still use the legacy names.

Every Gradus-owned learning module (semantic assessment, exercise index, course
draft, JEV grading, ...) keeps its calls in ``prompts/gradus/zh.yaml``, beside
the upstream pack rather than inside it. That Gradus pack ships only Chinese:
there is no translated copy to fall back to, so the call sites pin ``zh`` while
the upstream Mastery Path pack keeps following the active UI language.
``PromptManager`` owns the YAML parse, language fallback and cache;
``LearningPrompts`` is only the class-level accessor for that pack.
"""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any

from deeptutor.services.config import parse_language
from deeptutor.services.prompt.language import append_language_directive
from deeptutor.services.prompt.manager import get_prompt_manager

_PROMPT_DIR = Path(__file__).with_name("prompts")
_GRADUS_PROMPT_DIR = _PROMPT_DIR / "gradus"


class LearningPrompts:
    """Class accessor for the learning prompt pack (parsed by ``PromptManager``)."""

    @classmethod
    def load(cls, language: str = "en") -> dict[str, Any]:
        return get_prompt_manager().load_module_prompts(_GRADUS_PROMPT_DIR, language)

    @classmethod
    def value(cls, path: tuple[str, ...], language: str = "en") -> Any:
        """The value at *path*, raising when the pack or a key is missing."""
        value: Any = cls.load(language)
        for index, key in enumerate(path, 1):
            where = ".".join(path[:index])
            if not isinstance(value, dict):
                raise KeyError(f"learning prompt pack has no mapping at {where!r}")
            if key not in value:
                raise KeyError(f"learning prompt pack is missing {where!r}")
            value = value[key]
        return value

    @classmethod
    def text(cls, path: tuple[str, ...], language: str = "en") -> str:
        value = cls.value(path, language)
        if not isinstance(value, str) or not value:
            raise KeyError(
                f"learning prompt pack {'.'.join(path)!r} must be a non-empty string"
            )
        return value

    @classmethod
    def section(cls, name: str, language: str = "en") -> dict[str, Any]:
        value = cls.value((name,), language)
        if not isinstance(value, dict):
            raise KeyError(f"learning prompt pack section {name!r} must be a mapping")
        return value

    @classmethod
    def render(cls, template: str, **values: Any) -> str:
        """Fill ``{name}`` placeholders only; JSON braces stay literal."""
        return get_prompt_manager().render(template, **values)


class PromptValue:
    """A class attribute read from the learning pack when it is actually used.

    Import-time reads turned a missing deployment file into an import failure
    for every learner-facing module; the descriptor keeps that error at the
    call that needs the text, where it can be reported with the prompt path.
    """

    def __init__(self, path: tuple[str, ...], *, kind: str = "text") -> None:
        self._path = path
        self._kind = kind

    def __get__(self, instance: Any, owner: type | None = None) -> Any:
        value = LearningPrompts.value(self._path)
        where = ".".join(self._path)
        if self._kind == "text":
            if not isinstance(value, str) or not value:
                raise KeyError(f"learning prompt pack {where!r} must be a non-empty string")
            return value
        if self._kind == "list":
            if not isinstance(value, list):
                raise KeyError(f"learning prompt pack {where!r} must be a list")
            return list(value)
        if self._kind == "tuple":
            if not isinstance(value, list):
                raise KeyError(f"learning prompt pack {where!r} must be a list")
            return tuple(value)
        if self._kind == "dict":
            if not isinstance(value, dict):
                raise KeyError(f"learning prompt pack {where!r} must be a mapping")
            return dict(value)
        raise TypeError(f"unknown PromptValue kind {self._kind!r}")


def _get_nested(data: dict[str, Any], path: str, default: str = "") -> str:
    value: Any = data
    for part in path.split("."):
        if not isinstance(value, dict):
            return default
        value = value.get(part)
    return value if isinstance(value, str) else default


@lru_cache(maxsize=8)
def get_learning_prompts(language: str = "en") -> dict[str, Any]:
    """Load Mastery Path LLM prompts (always English; *language* ignored)."""
    _ = language
    return get_prompt_manager().load_module_prompts(_PROMPT_DIR, "en")


def prompt_text(language: str, path: str, default: str = "") -> str:
    return _get_nested(get_learning_prompts(language), path, default)


#: What a regeneration says when the learner asked for specific documents to
#: be included. Kept beside the templates rather than inside them because an
#: ordinary first draft must not carry an empty header for it.
_MUST_COVER_HEADERS = {
    "zh": "上一版路线漏掉了下面这些文件，这一版必须为每一个都安排位置：",
    "en": (
        "The previous route left these documents out. This one must give every "
        "single one of them a place:"
    ),
}


def _must_cover_block(language: str, must_cover: list[str]) -> str:
    if not must_cover:
        return ""
    zh = parse_language(language).lower().startswith("zh")
    header = _MUST_COVER_HEADERS["zh" if zh else "en"]
    listed = "\n".join(f"- {name}" for name in must_cover[:40])
    return f"\n{header}\n{listed}\n"


#: Authoring notes (sources, decisions) kept in a pack as HTML comments; never sent to a model.
_SOURCE_COMMENT = re.compile(r"<!--.*?-->\s*", re.DOTALL)


def strip_source_comments(text: str) -> str:
    """Remove ``<!-- ... -->`` authoring notes so sources and decision ids never reach the prompt."""
    return _SOURCE_COMMENT.sub("", text).strip()


def topic_generation_prompts(
    language: str,
    *,
    name: str,
    goal: str,
    sources_json: str,
    module_limit: int = 8,
    must_cover: list[str] | None = None,
) -> tuple[str, str]:
    prompts = get_learning_prompts(language)
    system_prompt = _get_nested(
        prompts,
        "topic.system",
        "You design coherent mastery-learning routes and return JSON only.",
    )
    from deeptutor.learning.objective_conditions import ObjectiveConditions

    enabled = ObjectiveConditions.enabled()
    system_prompt = system_prompt.replace(
        "{learning_objective_block}",
        "" if enabled else _get_nested(prompts, "topic.learning_objective_block"),
    )
    if enabled:
        lines = system_prompt.splitlines()
        for index, line in enumerate(lines):
            if line.lstrip().startswith('{"description":'):
                example = json.loads(line)
                for module in example["modules"]:
                    for point in module["knowledge_points"]:
                        point.pop("learning_objective", None)
                lines[index] = json.dumps(example, ensure_ascii=False)
        system_prompt = "\n".join(lines)
    user_template = _get_nested(
        prompts,
        "topic.user",
        "Design a route for {name}: {goal}. Sources: {sources_json}",
    )
    system_prompt = append_language_directive(
        strip_source_comments(system_prompt), parse_language(language)
    )
    # The cap travels in the prompt as well as being enforced after the fact:
    # a model told "3-8 modules" will not offer fourteen, so raising the
    # server-side limit alone would change nothing.
    system_prompt = system_prompt.replace("{module_limit}", str(max(3, int(module_limit or 8))))
    return system_prompt, user_template.format(
        name=name,
        goal=goal,
        sources_json=sources_json,
        must_cover_block=_must_cover_block(language, must_cover or []),
    )


DIAGNOSTIC_SYSTEM = prompt_text("en", "diagnostic.system")
DIAGNOSTIC_USER = prompt_text("en", "diagnostic.user")
EXPLAIN_SYSTEM = prompt_text("en", "explain.system")
EXPLAIN_USER = prompt_text("en", "explain.user")
FEYNMAN_SYSTEM = prompt_text("en", "feynman.system")
FEYNMAN_USER = prompt_text("en", "feynman.user")
PRACTICE_SYSTEM = prompt_text("en", "practice.system")
PRACTICE_USER = prompt_text("en", "practice.user")
ERROR_DIAGNOSIS_SYSTEM = prompt_text("en", "error_diagnosis.system")
ERROR_DIAGNOSIS_USER = prompt_text("en", "error_diagnosis.user")
REVIEW_SYSTEM = prompt_text("en", "review.system")
REVIEW_USER = prompt_text("en", "review.user")


__all__ = [
    "DIAGNOSTIC_SYSTEM",
    "DIAGNOSTIC_USER",
    "ERROR_DIAGNOSIS_SYSTEM",
    "ERROR_DIAGNOSIS_USER",
    "EXPLAIN_SYSTEM",
    "EXPLAIN_USER",
    "FEYNMAN_SYSTEM",
    "FEYNMAN_USER",
    "PRACTICE_SYSTEM",
    "PRACTICE_USER",
    "REVIEW_SYSTEM",
    "REVIEW_USER",
    "get_learning_prompts",
    "prompt_text",
    "topic_generation_prompts",
]
