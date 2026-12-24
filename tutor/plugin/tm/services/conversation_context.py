"""Budgeted conversation inputs shared by planning and writing."""

from __future__ import annotations

import json
from collections.abc import Mapping, MutableMapping
from typing import Any

import math
import re
from typing import Dict, List, Optional, Sequence, Tuple

from ..infra import prompt_registry as _prompt_files
from .math_delimiters import normalize_double_delimiters
from .turn_boundary import split_session_summary


def summary_archive_ids(summary: str) -> frozenset[str]:
    """Only explicit archive_ids arrays authorize reads; free text and covered ids do not."""
    try:
        root = json.loads(summary)
    except (ValueError, TypeError):
        return frozenset()
    ids: set[str] = set()

    def collect(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                if key == "archive_ids" and isinstance(child, list):
                    ids.update(item for item in child if isinstance(item, str))
                else:
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(root)
    return frozenset(ids)


def attach_session_context(owner: Any, contract: MutableMapping[str, Any], messages: Any,
                           sources: list[Any], user_valves: Any = None, writer_id: str | None = None,
                           user_text: str | None = None) -> list[Any]:
    """Keep one summary and up to four turns under the smaller planner/writer 60% guard.

    Summary JSON is either retained verbatim or dropped whole before shrinking recent turns.
    """
    contract.pop("_recent_turns", None)
    contract.pop("_session_summary", None)
    contract["_session_archive_ids"] = frozenset()
    summary, rest = split_session_summary(messages)
    contract["_session_archive_ids"] = summary_archive_ids(summary)
    rows = [{"role": m.role, "content": history_math(m.text)}
            for m in rest if m.role in ("user", "assistant")]
    turns = ConversationContext.turns(rows)
    if not summary and not turns:
        return sources
    text = str(contract.get("user_text") or "") if user_text is None else str(user_text)
    runtime_dir = str(getattr(getattr(owner, "valves", None), "runtime_dir", "") or "")
    kept, kept_sources, _text, actions = ContextBudget.fit(
        turns, list(sources or []), text, "",
        context_window(owner, user_valves, writer_id),
        runtime_dir=runtime_dir, summary_text=summary)
    contract["_recent_turns"] = kept
    if summary and "drop_summary" not in actions:
        contract["_session_summary"] = summary
    else:
        # Without the summary in the prompt, no archive id is visible, so read_source is not offered.
        contract["_session_archive_ids"] = frozenset()
    owner._log("warning" if "over_budget" in actions else "info", "writer_recent_turns",
               turns=len(kept), sources=len(kept_sources), summary=bool(contract.get("_session_summary")),
               reduced=",".join(actions) or "-")
    return kept_sources


def history_math(text: Any) -> str:
    """Earlier turns re-enter the prompts with paired math delimiters written as dollars.

    The writer and planner are asked for ``$…$``; history that still shows ``\\(…\\)`` or
    ``\\\\(…\\\\)`` teaches them the other form. Unpaired delimiters stay as they are.
    """
    if not isinstance(text, str) or "\\" not in text:
        return text if isinstance(text, str) else str(text or "")
    return normalize_double_delimiters(text, dollars=True)[0]


def recent_pairs(contract: Any) -> list[tuple[str, str]]:
    """Kept student/teacher text in chronological order."""
    turns = contract.get("_recent_turns") if isinstance(contract, Mapping) else None
    return [(str(turn.get("student") or ""), str(turn.get("teacher") or ""))
            for turn in turns or [] if isinstance(turn, Mapping)]


class TokenEstimate:
    """Rough token count: one per CJK character, one per four other characters (rounded up)."""

    _CJK = re.compile(r"[　-鿿가-힯＀-￯]")

    @classmethod
    def of(cls, text: Any) -> int:
        text = str(text or "")
        cjk = len(cls._CJK.findall(text))
        return cjk + math.ceil((len(text) - cjk) / 4)


class ConversationContext:
    """The last four full turns before the student's current message, as (student, teacher) pairs."""

    MAX_TURNS = 4
    SUMMARY_CHARS = 80

    @staticmethod
    def _text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(str(p.get("text") or "") for p in content
                             if isinstance(p, Mapping) and isinstance(p.get("text"), str))
        return ""

    @classmethod
    def turns(cls, messages: Any) -> List[Dict[str, str]]:
        rows = [m for m in (messages or []) if isinstance(m, Mapping) and m.get("role") in ("user", "assistant")]
        if rows and rows[-1].get("role") == "user":
            rows = rows[:-1]
        turns: List[Dict[str, str]] = []
        for m in rows:
            text = cls._text(m.get("content"))
            if m.get("role") == "user":
                turns.append({"student": text, "teacher": ""})
            elif turns and not turns[-1]["teacher"]:
                turns[-1]["teacher"] = text
            else:
                turns.append({"student": "", "teacher": text})
        return turns[-cls.MAX_TURNS:]

    @classmethod
    def compress(cls, turn: Mapping[str, str], *, runtime_dir: str = "") -> Dict[str, str]:
        """Student's words kept; the teacher's reply reduced to its first line (at most 80 characters)."""
        first = next((ln.strip() for ln in str(turn.get("teacher") or "").splitlines() if ln.strip()), "")
        return {"student": str(turn.get("student") or ""),
                "teacher": _prompt_files.PromptRegistry(runtime_dir or None).get(
                    "conversation_context/summary_prefix") + first[: cls.SUMMARY_CHARS],
                "compressed": "1"}

    @staticmethod
    def render(turns: Sequence[Mapping[str, str]], *, runtime_dir: str = "") -> str:
        if not turns:
            return ""
        registry = _prompt_files.PromptRegistry(runtime_dir or None)
        lines = [registry.get("conversation_context/context_header")]
        empty = registry.get("conversation_context/context_empty")
        for i, t in enumerate(turns, 1):
            lines.append(registry.render("conversation_context/context_student_line", i=i,
                                         student=t.get("student") or empty))
            lines.append(registry.render("conversation_context/context_teacher_line", i=i,
                                         teacher=t.get("teacher") or empty))
        return "\n".join(lines)


class ContextBudget:
    """The 60 % conversation guard (128K-context models): compress the oldest kept turn first, then drop
    retrieved passages from the end (at least one is kept)."""

    SHARE = 0.6
    DEFAULT_WINDOW = 128_000
    #: System prompts, contract, blueprint and instructions that are assembled after this check.
    PROMPT_RESERVE_TOKENS = 24_000

    @classmethod
    def window(cls, model_entry: Any) -> int:
        if isinstance(model_entry, Mapping):
            for key in ("context_window", "context_tokens", "max_context_tokens"):
                value = model_entry.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    return value
        return cls.DEFAULT_WINDOW

    #: Marker of a cut inside a clipped text (head and tail are kept).
    CUT_MARK = "…［中略］…"
    #: Per-text caps tried in order once the oldest turn is compressed and only one passage is left.
    CLIP_CAPS = (4000, 2000, 1000, 500, 200)

    @classmethod
    def clip(cls, text: str, cap: int) -> str:
        """``text`` cut to about ``cap`` characters: head and tail kept, ``CUT_MARK`` in between."""
        text = str(text or "")
        if len(text) <= cap:
            return text
        half = max(1, cap // 2)
        return text[:half] + cls.CUT_MARK + text[-half:]

    @classmethod
    def fit(cls, turns: List[Dict[str, str]], sources: List[Any], user_text: str, fixed_text: str,
            window: int, *, runtime_dir: str = "", summary_text: str = ""
            ) -> Tuple[List[Dict[str, str]], List[Any], str, List[str]]:
        """``(turns, sources, user_text, actions)``. Order: compress the oldest kept turn, drop passages from the end
        (one is kept), clip the kept turns and the current message to shrinking caps, drop the oldest turns. If it
        still does not fit, the last action is ``over_budget`` (the caller logs it); it is never silent."""
        limit = int(window * cls.SHARE)
        turns = [dict(t) for t in turns]
        sources = list(sources)
        actions: List[str] = []

        def total() -> int:
            return (cls.PROMPT_RESERVE_TOKENS + TokenEstimate.of(user_text) + TokenEstimate.of(fixed_text)
                    + TokenEstimate.of(summary_text)
                    + TokenEstimate.of(ConversationContext.render(turns, runtime_dir=runtime_dir))
                    + sum(TokenEstimate.of(s if isinstance(s, str) else json.dumps(s, ensure_ascii=False))
                          for s in sources))

        if total() > limit and turns and not turns[0].get("compressed"):
            turns[0] = ConversationContext.compress(turns[0], runtime_dir=runtime_dir)
            actions.append("compress_turn")
        while total() > limit and len(sources) > 1:
            sources.pop()
            actions.append("drop_source")
        # A JSON summary is kept whole or dropped whole; it goes only after the cheaper cuts, before the
        # recent verbatim turns are clipped, since on a long session it is the only record of older turns.
        if total() > limit and summary_text:
            summary_text = ""
            actions.append("drop_summary")
        for cap in cls.CLIP_CAPS:
            if total() <= limit:
                break
            turns = [{**t, "student": cls.clip(t.get("student", ""), cap),
                      "teacher": cls.clip(t.get("teacher", ""), cap)} for t in turns]
            user_text = cls.clip(user_text, cap)
            if "clip_text" not in actions:
                actions.append("clip_text")
        while total() > limit and turns:
            turns.pop(0)
            actions.append("drop_turn")
        if total() > limit:
            actions.append("over_budget")
        return turns, sources, user_text, actions



def context_window(owner: Any, user_valves: Any, writer_id: Optional[str] = None) -> int:
    """The smaller context window of the planner and (when known) the writer model."""
    windows = []
    try:
        mid = owner._planner_id(user_valves, "simple")
        windows.append(ContextBudget.window(owner._reg_obj.resolve_model(mid)))
    except Exception:  # noqa: BLE001 - an unknown model uses the 128K default
        windows.append(ContextBudget.DEFAULT_WINDOW)
    if writer_id:
        try:
            windows.append(ContextBudget.window(owner._reg_obj.resolve_model(writer_id)))
        except Exception:  # noqa: BLE001
            windows.append(ContextBudget.DEFAULT_WINDOW)
    return min(windows)
