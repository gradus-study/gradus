"""Compatibility query-expander surface backed by the class-based language lane."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
import json
import re
import time
from typing import Any

from .config import LibrarySearchConfig
from .intent import RetrievalIntent
from .lanes import SourceLaneQueryWriter
from .language import QueryText
from .prompt_pack import LibrarySearchPrompts


@dataclass(frozen=True, slots=True)
class ExpandedQueries:
    """Backward-compatible expansion result for injected expanders."""

    queries: list[str]
    generation: str
    language_queries: dict[str, list[str]] | None = None
    group_sources: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    language_query_sources: dict[str, list[str]] = field(default_factory=dict)


class QueryExpander:
    """Compatibility contract implemented by injected one-call expanders."""

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        """Return an expansion result for ``original``."""
        raise NotImplementedError


class DeterministicQueryExpander(QueryExpander):
    """Expose source-only language renderings through the legacy interface."""

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        """Return complete per-language source renderings."""
        question = QueryText(original)
        languages = {
            language: [question.render(language)]
            for language in question.content_languages
            if question.render(language)
        }
        if not languages:
            neutral = question.render("neutral")
            languages = {"neutral": [neutral]} if neutral else {}
        queries = SourceLaneQueryWriter.variants(
            original,
            max_queries=max_queries,
        )
        return ExpandedQueries(
            queries,
            "fallback",
            languages,
            {language: "source" for language in languages},
            (("neutral_only",) if "neutral" in languages else ()),
            {language: ["source"] * len(values) for language, values in languages.items()},
        )


def deterministic_variants(original: str, *, max_queries: int) -> list[str]:
    return SourceLaneQueryWriter.variants(original, max_queries=max_queries)


def build_query_expander(config: LibrarySearchConfig) -> QueryExpander:
    """Build the compatibility expander; production uses two lane writers."""
    del config
    return DeterministicQueryExpander()


# ---- per-concept sub-queries for multi-concept questions --------

CONCEPT_COMPARE_INTENT = "concept_compare"
# The tm-service intent table names the same contract action
# ``intent_concept_compare``; both ids trigger decomposition.
CONCEPT_COMPARE_INTENTS = frozenset({CONCEPT_COMPARE_INTENT, "intent_concept_compare"})
CONCEPT_MIN = 2
CONCEPT_MAX = 4
# A decomposition reply may name 1 to 4 concepts (the deterministic split keeps 2).
CONCEPT_PLAN_MIN = 1
# The planner's need_more round is one concept round, never decomposed.
NEED_MORE_INTENTS = frozenset({"need_more", "intent_need_more"})


class DefinitionSubquery:
    """One deterministic definition subquery per concept (no LLM call).

    A concept with any CJK character gives ``"<stem> 定义"`` where the stem
    drops one trailing 性 or 的 (one character only); an empty
    stem gives ``()``. Any other concept gives ``"<concept> definition"``.
    A concept that already names 定义 / definition gets none
    (no ``"bounded sequence definition definition"``).
    """

    _CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
    SUFFIXES = ("性", "的")

    @classmethod
    def of(cls, concept: str) -> tuple[str, ...]:
        text = str(concept or "").strip()
        if not text:
            return ()
        if "定义" in text or "definition" in text.casefold():
            return ()
        if cls._CJK.search(text):
            stem = (text[:-1] if text.endswith(cls.SUFFIXES) else text).strip()
            return (f"{stem} 定义",) if stem else ()
        return (f"{text} definition",)

    @classmethod
    def extend(cls, queries: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
        """Each concept's queries followed by its definition subquery, deduplicated."""
        return {
            concept: tuple(dict.fromkeys([*values, *cls.of(concept)]))
            for concept, values in queries.items()
        }


def definition_subqueries(concept: str) -> tuple[str, ...]:
    """``("<stem> 定义",)``, ``("<concept> definition",)`` or ``()``."""
    return DefinitionSubquery.of(concept)


@dataclass(frozen=True, slots=True)
class ConceptPlan:
    """Result of the single optional concept-decomposition LLM call."""

    status: str  # "used" | "fallback_split" | "skipped" | "failed" | "budget_skipped"
    concepts: tuple[str, ...] = ()
    queries: dict[str, tuple[str, ...]] = field(default_factory=dict)
    llm_calls: int = 0
    # Usage of the one call. ``None`` means unknown (never recorded as 0).
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost: float | None = None
    usage_recorded: bool = False
    # The concept's sub-question from the reply (validated; may be absent).
    sub_questions: dict[str, str] = field(default_factory=dict)

    def with_status(self, status: str) -> "ConceptPlan":
        return ConceptPlan(
            status,
            self.concepts,
            dict(self.queries),
            self.llm_calls,
            self.input_tokens,
            self.output_tokens,
            self.cost,
            self.usage_recorded,
            dict(self.sub_questions),
        )

    def with_lane_queries(self, lane_queries: Sequence[str]) -> "ConceptPlan":
        """The plan with lane queries merged into the concept queries.

        A lane query joins every concept whose name it contains (case-folded);
        a lane query that names no concept joins every concept. Each concept's
        own queries stay first; duplicates are dropped.
        """
        texts = [str(text).strip() for text in lane_queries if str(text or "").strip()]
        merged: dict[str, list[str]] = {
            concept: list(self.queries.get(concept, ())) for concept in self.concepts
        }
        for text in dict.fromkeys(texts):
            folded = text.casefold()
            named = [concept for concept in self.concepts if concept.casefold() in folded]
            for concept in named or list(self.concepts):
                if text not in merged[concept]:
                    merged[concept].append(text)
        return ConceptPlan(
            self.status,
            self.concepts,
            {concept: tuple(values) for concept, values in merged.items()},
            self.llm_calls,
            self.input_tokens,
            self.output_tokens,
            self.cost,
            self.usage_recorded,
            dict(self.sub_questions),
        )

    def to_public(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "concepts": list(self.concepts),
            "llm_calls": int(self.llm_calls),
        }

    def usage_public(self) -> dict[str, Any]:
        """Usage of the concept call; ``None`` values mean unknown, never zero."""
        return {
            "llm_calls": int(self.llm_calls),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost": self.cost,
            "usage_recorded": self.usage_recorded,
        }


class DeterministicSplitter:
    """Split a comparison question into concepts without any LLM call."""

    MAX_CONCEPTS = CONCEPT_MAX
    _COMPARE = re.compile(r"\bcompare\s+(.+?)\s+with\s+(.+)", re.IGNORECASE | re.DOTALL)
    _SEPARATORS = re.compile(
        r"以及|与|和|及|\s+and\s+|\s+vs\.?(?:\s+|$)|\s+versus\s+",
        re.IGNORECASE,
    )
    _LEADING = re.compile(r"^(?:compare\s+|比较\s*)", re.IGNORECASE)
    _TRAILING_WORDS = ("的区别", "的关系", "的联系", "的异同", "有什么不同")
    _TRAILING_PUNCTUATION = "?？。.!！,，;；:："

    @classmethod
    def _clean(cls, text: str) -> str:
        value = str(text or "").strip()
        changed = True
        while changed and value:
            changed = False
            stripped = value.rstrip(cls._TRAILING_PUNCTUATION).rstrip()
            if stripped != value:
                value, changed = stripped, True
            for word in cls._TRAILING_WORDS:
                if value.endswith(word):
                    value, changed = value[: -len(word)].rstrip(), True
        return value

    @classmethod
    def split(cls, question: str) -> tuple[str, ...]:
        text = str(question or "").strip()
        compared = cls._COMPARE.search(text)
        if compared is not None:
            parts = [compared.group(1), compared.group(2)]
        else:
            parts = cls._SEPARATORS.split(cls._LEADING.sub("", text))
        concepts: list[str] = []
        for part in parts:
            cleaned = cls._clean(part)
            if cleaned and cleaned not in concepts:
                concepts.append(cleaned)
        concepts = concepts[: cls.MAX_CONCEPTS]
        return tuple(concepts) if len(concepts) >= CONCEPT_MIN else ()


def deterministic_split(question: str) -> tuple[str, ...]:
    """Split on 与/和/及/以及/and/vs/versus or ``compare X with Y``; 2-4 concepts or ``()``."""
    return DeterministicSplitter.split(question)


class ConceptDecomposer:
    """Build the concept prompt, make the one LLM call, and validate the reply."""

    @staticmethod
    def prompt(question: str, intent: RetrievalIntent | None) -> str:
        """The only library_search prompt that contains the literal word ``concepts``.

        Every question is decomposed; the reply decides
        the count (1 to 4), guided by the shape of the question.
        """
        prompts = LibrarySearchPrompts.section("concept_decomposer")
        lines = [
            prompts["intro"],
            prompts["count"],
            prompts["queries"],
            prompts["json_only"],
            LibrarySearchPrompts.render(prompts["question"], question=str(question or "")[:1000]),
        ]
        if intent is not None and intent.intent_text:
            lines.append(LibrarySearchPrompts.render(prompts["intent"], intent=intent.intent_text))
        return "\n".join(lines)

    @staticmethod
    def _json_object(raw: str) -> Any:
        text = str(raw or "").strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL)
        if fenced is not None:
            text = fenced.group(1)
        return json.loads(text)

    @classmethod
    def parse(
        cls,
        raw: str,
    ) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]]] | None:
        """Return ordered concepts and their queries, or ``None`` when invalid.

        1 to 4 concepts; a longer list keeps its first four.
        """
        parsed = cls.parse_with_sub_questions(raw)
        return None if parsed is None else (parsed[0], parsed[1])

    @classmethod
    def parse_with_sub_questions(
        cls,
        raw: str,
    ) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]], dict[str, str]] | None:
        """``parse`` plus each concept's ``sub_question`` (kept only when it names its concept)."""
        try:
            payload = cls._json_object(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("concepts"), list):
            return None
        items = payload["concepts"][:CONCEPT_MAX]
        if not CONCEPT_PLAN_MIN <= len(items):
            return None
        sub_questions: dict[str, str] = {}
        concepts: list[str] = []
        queries: dict[str, tuple[str, ...]] = {}
        for item in items:
            name = item.get("concept") if isinstance(item, dict) else None
            values = item.get("queries") if isinstance(item, dict) else None
            if not isinstance(name, str) or not name.strip() or not isinstance(values, list):
                return None
            cleaned = tuple(
                value.strip() for value in values if isinstance(value, str) and value.strip()
            )
            if not cleaned:
                return None
            if name.strip() in queries:
                continue  # A repeated concept name is dropped, not fatal
            concepts.append(name.strip())
            queries[name.strip()] = cleaned
            sub = item.get("sub_question")
            if isinstance(sub, str) and name.strip().casefold() in sub.casefold() and sub.strip():
                sub_questions[name.strip()] = " ".join(sub.split())[:300]
        return tuple(concepts), queries, sub_questions

    @staticmethod
    def _usage(raw_usage: Any) -> dict[str, Any]:
        """Normalize client usage; unknown values stay ``None`` (never 0)."""
        usage = raw_usage if isinstance(raw_usage, dict) else {}

        def number(key: str, kind: type) -> Any:
            value = usage.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return kind(value)

        values = {
            "input_tokens": number("input_tokens", int),
            "output_tokens": number("output_tokens", int),
            "cost": number("cost", float),
        }
        values["usage_recorded"] = any(value is not None for value in values.values())
        return values

    @classmethod
    async def _call(
        cls, llm_client: Any, prompt: str, complete_kwargs: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        with_usage = getattr(llm_client, "complete_with_usage", None)
        if callable(with_usage):
            raw, usage = await with_usage(prompt, **complete_kwargs)
            return str(raw or ""), cls._usage(usage)
        raw = await llm_client.complete(prompt, **complete_kwargs)
        return str(raw or ""), cls._usage(None)

    # A reply that fails parsing is asked once more;
    # provider errors and timeouts are not retried (latency budget).
    PARSE_ATTEMPTS = 2

    @staticmethod
    def _add_usage(total: dict[str, Any] | None, usage: dict[str, Any]) -> dict[str, Any]:
        """Sum two calls' usage; a value unknown in either call stays ``None``."""
        if total is None:
            return dict(usage)
        summed: dict[str, Any] = {}
        for key in ("input_tokens", "output_tokens", "cost"):
            left, right = total.get(key), usage.get(key)
            summed[key] = None if left is None or right is None else left + right
        summed["usage_recorded"] = bool(total.get("usage_recorded") or usage.get("usage_recorded"))
        return summed

    @classmethod
    async def run(
        cls,
        question: str,
        *,
        intent: RetrievalIntent | None,
        llm_client: Any,
        multi_concept: bool,
        timeout_seconds: float,
        complete_kwargs: dict[str, Any] | None = None,
    ) -> ConceptPlan:
        """At most two calls (one retry after a bad reply); failures are soft."""
        # Every intent is decomposed except the planner's need_more round.
        triggered = (
            intent is None or intent.intent_id not in NEED_MORE_INTENTS
        ) or multi_concept is True
        if not triggered or llm_client is None:
            return ConceptPlan("skipped")
        compare = (
            intent is not None and intent.intent_id in CONCEPT_COMPARE_INTENTS
        ) or multi_concept is True
        prompt = cls.prompt(question, intent)
        usage: dict[str, Any] | None = None
        calls = 0
        # Both calls share one concept deadline.
        deadline = time.monotonic() + max(0.05, float(timeout_seconds))
        for _attempt in range(cls.PARSE_ATTEMPTS):
            calls += 1
            try:
                raw, reply_usage = await asyncio.wait_for(
                    cls._call(llm_client, prompt, dict(complete_kwargs or {})),
                    timeout=max(0.05, deadline - time.monotonic()),
                )
            except Exception:  # noqa: BLE001 - any provider failure or timeout fails the plan
                # The failed call reports no usage; the earlier call's usage is kept.
                return cls._fallback(question, usage or {}, calls, compare)
            usage = cls._add_usage(usage, reply_usage)
            parsed = cls.parse_with_sub_questions(raw)
            if parsed is not None:
                return ConceptPlan(
                    "used", parsed[0], DefinitionSubquery.extend(parsed[1]), calls, **usage,
                    sub_questions=parsed[2],
                )
        return cls._fallback(question, usage or {}, calls, compare)

    @staticmethod
    def _fallback(
        question: str, usage: dict[str, Any], calls: int = 1, compare: bool = True
    ) -> ConceptPlan:
        """Deterministic split after the failed call(s); no new call.

        Only a comparison (intent or ``multi_concept``) is split by the
        与/和/及/and/vs rule; any other intent fails the plan and so collapses to the old path.
        """
        concepts = deterministic_split(question) if compare else ()
        if len(concepts) < CONCEPT_MIN:
            return ConceptPlan("failed", llm_calls=calls, **usage)
        return ConceptPlan(
            "fallback_split",
            concepts,
            DefinitionSubquery.extend({concept: (concept,) for concept in concepts}),
            calls,
            **usage,
        )


async def decompose_concepts(
    question: str, *, intent: RetrievalIntent | None, llm_client: Any, multi_concept: bool = False,
    timeout_seconds: float = 10.0, complete_kwargs: dict[str, Any] | None = None,
) -> ConceptPlan:
    """Split a multi-concept question with one LLM call, retried once after a bad reply."""
    return await ConceptDecomposer.run(
        question, intent=intent, llm_client=llm_client, multi_concept=multi_concept,
        timeout_seconds=timeout_seconds, complete_kwargs=complete_kwargs,
    )


__all__ = [
    "CONCEPT_COMPARE_INTENT",
    "CONCEPT_COMPARE_INTENTS",
    "CONCEPT_PLAN_MIN",
    "NEED_MORE_INTENTS",
    "ConceptDecomposer",
    "ConceptPlan",
    "decompose_concepts",
    "definition_subqueries",
    "deterministic_split",
    "DeterministicSplitter",
    "DeterministicQueryExpander",
    "ExpandedQueries",
    "QueryExpander",
    "build_query_expander",
    "deterministic_variants",
    "DefinitionSubquery",
]
