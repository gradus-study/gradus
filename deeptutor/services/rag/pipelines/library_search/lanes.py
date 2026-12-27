"""Query lanes: each language writes, checks and runs its own full-text queries.

``LanguageLane.generate_round`` runs one round for one language; the caller merges and ranks the
hits. ``JudgeLedger`` counts the JEV requests that figure selection may spend.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import json
import logging
import re
import time
from typing import Any

from .config import LibrarySearchConfig
from .intent import RetrievalIntent
from .judge import (
    FigureJudgeResult,
    JudgeError,
    JudgeNotConfigured,
    JudgeUnavailable,
)
from .language import (
    LaneIsolationGuard,
    LanguageQueryValidator,
    QueryText,
    SpanSplitter,
    normalize_key,
)
from .prompt_pack import LibrarySearchPrompts

logger = logging.getLogger(__name__)


class PoolAllocator:
    """Classify chunk text by language."""

    # Math markup is not prose, so it never counts as English.
    _LATEX = re.compile(
        r"\$\$.*?\$\$|\$[^$]*\$|\\\(.*?\\\)|\\\[.*?\\\]|\\[A-Za-z]+",
        re.DOTALL,
    )

    @classmethod
    def strip_math(cls, text: str) -> str:
        """Remove ``$$…$$``, ``$…$``, ``\\(…\\)``, ``\\[…\\]`` and ``\\command`` tokens."""
        return cls._LATEX.sub(" ", str(text or ""))

    @classmethod
    def language(cls, text: str) -> str:
        """Classify text as ``zh``, ``en`` or ``other`` by CJK/ASCII letter share."""
        cjk = 0
        ascii_letters = 0
        for char in cls.strip_math(text):
            if "\u4e00" <= char <= "\u9fff":
                cjk += 1
            elif ("a" <= char <= "z") or ("A" <= char <= "Z"):
                ascii_letters += 1
        total = cjk + ascii_letters
        if total == 0:
            return "other"
        return "zh" if cjk * 4 >= total else "en"


def chunk_language(text: str) -> str:
    """Return ``zh``, ``en`` or ``other`` for chunk text."""
    return PoolAllocator.language(text)


@dataclass(frozen=True, slots=True)
class LaneQuery:
    """One query executed by a language lane with provenance and round."""

    language: str
    text: str
    sources: frozenset[str]
    round: int


@dataclass(frozen=True, slots=True)
class QueryFeedback:
    """Observed hit count and best JEV score for one prior lane query."""

    query: str
    hits: int
    max_jev_score: float | None


@dataclass(frozen=True, slots=True)
class LaneFeedback:
    """Feedback derived only from retrieval statistics, never knowledge text."""

    entries: tuple[QueryFeedback, ...] = ()


@dataclass(frozen=True, slots=True)
class LaneProposal:
    """A writer's candidate strings and source metadata for one lane round."""

    queries: list[str]
    generation: str = "fallback"
    warnings: list[str] = field(default_factory=list)
    # The writer's discipline scope (``discipline_scope.LaneScope``); ``None`` = the writer gave none.
    scope: Any = None

    def __init__(
        self,
        queries: Sequence[str] = (),
        generation: str = "fallback",
        warnings: Sequence[str] = (),
        scope: Any = None,
    ) -> None:
        object.__setattr__(self, "queries", [str(value) for value in queries])
        object.__setattr__(self, "generation", str(generation or "fallback"))
        object.__setattr__(self, "warnings", [str(value) for value in warnings])
        object.__setattr__(self, "scope", scope)


class LaneQueryWriter(ABC):
    """Produce language-specific query strings for one lane round."""

    #: Whether ``propose`` takes a ``scope_board`` and returns the round's discipline scope.
    accepts_scope: bool = False

    @property
    def replaces_source_render(self) -> bool:
        """Return whether this writer's first proposal replaces the source render."""
        return False

    @abstractmethod
    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: Sequence[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
        intent: RetrievalIntent | None = None,
    ) -> LaneProposal:
        """Return at most ``limit`` candidate strings for this round."""


class LLMLaneQueryWriter(LaneQueryWriter):
    """Ask one configured LLM for queries (and the discipline scope) in exactly one lane language."""

    accepts_scope = True

    def __init__(
        self,
        language: str,
        config: LibrarySearchConfig,
        llm_client: Any,
    ) -> None:
        self.language = str(language)
        self.config = config
        self.llm_client = llm_client
        self.calls = 0

    def _prompt(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: Sequence[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
        intent: RetrievalIntent | None = None,
        scope_board: Any | None = None,
    ) -> str:
        language_name = "Chinese (zh)" if self.language == "zh" else "English (en)"
        prompts = LibrarySearchPrompts.section("lane_query_writer")
        lines = [
            LibrarySearchPrompts.render(
                prompts["head"],
                limit=max(0, int(limit)),
                language_name=language_name,
            ),
            LibrarySearchPrompts.render(prompts["question"], question=question.text[:1000]),
        ]
        if scope_board is None:
            lines.insert(1, prompts["json_only"])
        else:
            lines.extend(scope_board.prompt_lines(round_no))
        if intent is not None:
            types = ", ".join(intent.required_types) or "any"
            lines.append(
                LibrarySearchPrompts.render(
                    prompts["intent"],
                    intent=intent.intent_text or intent.intent_id,
                    types=types,
                )
            )
        if round_no > 1:
            lines.append(
                LibrarySearchPrompts.render(
                    prompts["used"],
                    used=json.dumps([entry.text for entry in used], ensure_ascii=False),
                )
            )
            entries = list(feedback.entries if feedback is not None else ())
            lines.append(
                LibrarySearchPrompts.render(
                    prompts["feedback"],
                    feedback=json.dumps(
                        [
                            {
                                "query": entry.query,
                                "hits": entry.hits,
                                "max_jev_score": entry.max_jev_score,
                            }
                            for entry in entries
                        ],
                        ensure_ascii=False,
                    ),
                )
            )
            lines.append(prompts["different"])
        return "\n".join(lines)

    @staticmethod
    def _payload(raw: str) -> dict[str, Any]:
        payload = json.loads(str(raw or ""))
        if not isinstance(payload, dict) or not isinstance(payload.get("queries"), list):
            raise ValueError("lane writer did not return a queries list")
        return payload

    @staticmethod
    def _queries(payload: Mapping[str, Any]) -> tuple[str, ...]:
        return tuple(
            str(value).strip()
            for value in payload["queries"]
            if str(value or "").strip()
        )

    @classmethod
    def _parse(cls, raw: str) -> tuple[str, ...]:
        return cls._queries(cls._payload(raw))

    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: Sequence[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
        intent: RetrievalIntent | None = None,
        scope_board: Any | None = None,
    ) -> LaneProposal:
        """Return a clean raw proposal or an empty writer-failure proposal."""
        self.calls += 1
        prompt = self._prompt(
            question,
            round_no=round_no,
            used=used,
            feedback=feedback,
            limit=limit,
            intent=intent,
            scope_board=scope_board,
        )
        kwargs: dict[str, Any] = {}
        if self.config.query_model:
            kwargs["model"] = self.config.query_model
        system_prompt = LibrarySearchPrompts.optional_text("lane_query_writer", "system")
        if system_prompt:
            kwargs["system_prompt"] = system_prompt
        try:
            raw = await asyncio.wait_for(
                self.llm_client.complete(prompt, **kwargs),
                timeout=self.config.query_timeout_seconds,
            )
            payload = self._payload(str(raw or ""))
            queries = self._queries(payload)
            if scope_board is None:
                return LaneProposal(queries[: max(0, int(limit))], "llm")
            scope = scope_board.catalog.parse(payload.get("scope"))
            warnings = ("scope_parse_failed",) if scope.parse_failed else ()
            return LaneProposal(queries[: max(0, int(limit))], "llm", warnings, scope)
        except Exception as exc:
            failed = scope_board.catalog.parse(None) if scope_board is not None else None
            return LaneProposal(
                (),
                "fallback",
                (
                    f"writer_failed:{type(exc).__name__}",
                    *(("scope_parse_failed",) if failed is not None else ()),
                ),
                failed,
            )


class SourceLaneQueryWriter(LaneQueryWriter):
    """Return the complete source rendering for a lane only in round one."""

    def __init__(self, language: str) -> None:
        self.language = str(language)

    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: Sequence[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
        intent: RetrievalIntent | None = None,
    ) -> LaneProposal:
        """Return the source render in round one and nothing afterward."""
        del used, feedback, intent
        if round_no != 1 or limit <= 0:
            return LaneProposal()
        if question.primary_language == "neutral":
            rendered = question.render("neutral")
        elif question.has_content(self.language):
            rendered = question.render(self.language)
        else:
            rendered = ""
        if not rendered:
            return LaneProposal()
        return LaneProposal((rendered,), "source")

    @classmethod
    def variants(cls, original: str, *, max_queries: int) -> list[str]:
        """Render source language queries for the compatibility wrapper."""
        question = QueryText(original)
        order = [question.primary_language]
        order.extend(
            language
            for language in ("zh", "en", "neutral")
            if language not in order
        )
        values: list[str] = []
        for language in order:
            if len(values) >= max(1, int(max_queries)):
                break
            if language == "neutral":
                if question.content_languages:
                    continue
                rendered = question.render("neutral")
            else:
                rendered = (
                    question.render(language)
                    if question.has_content(language)
                    else ""
                )
            if rendered:
                values.append(rendered)
        return values


class BookLanguageQueries:
    """The deterministic book-language query of a book-scoped search.

    Gate revision 3: only the exercise position
    (chapter and number, same parser as the position locator) is rendered in the
    book language; no type-word or symbol query is sent. No LLM call, no translation.
    """

    @staticmethod
    def position_query(chapter: int, number: int, language: str) -> str:
        if language == "en":
            return f"chapter {int(chapter)} exercise {int(number)}"
        return f"第{int(chapter)}章 习题 {int(number)}"

    @classmethod
    def build(
        cls,
        question: QueryText,
        language: str,
        intent: RetrievalIntent | None,
    ) -> tuple[str, ...]:
        """``(position query,)`` in ``language``, or ``()`` without a parsed position."""
        del intent
        from .position import parse_position

        ref = parse_position(question.text)
        if ref is None:
            return ()
        return (cls.position_query(ref.chapter, ref.number, language),)


class BookLanguageQueryWriter(LaneQueryWriter):
    """A lane writer that guarantees a round-one query in the book language.

    It wraps the lane's own writer and appends the deterministic
    ``BookLanguageQueries`` after the writer's proposal in round one, so the lane
    still prefers the writer's queries and only falls back when they are missing
    or rejected by the lane validator.
    """

    def __init__(self, inner: LaneQueryWriter, fallback: Sequence[str]) -> None:
        self.inner = inner
        self.fallback = tuple(str(value) for value in fallback if str(value or "").strip())

    @property
    def replaces_source_render(self) -> bool:
        return self.inner.replaces_source_render

    @property
    def accepts_scope(self) -> bool:  # type: ignore[override]
        return bool(getattr(self.inner, "accepts_scope", False))

    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: Sequence[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
        intent: RetrievalIntent | None = None,
        scope_board: Any | None = None,
    ) -> LaneProposal:
        extra: dict[str, Any] = {"scope_board": scope_board} if scope_board is not None and self.accepts_scope else {}
        proposal = await self.inner.propose(
            question,
            round_no=round_no,
            used=used,
            feedback=feedback,
            limit=limit,
            intent=intent,
            **extra,
        )
        if round_no != 1 or not self.fallback:
            return proposal
        queries = list(proposal.queries)
        queries.extend(value for value in self.fallback if value not in queries)
        return LaneProposal(queries, proposal.generation, proposal.warnings, proposal.scope)


class ExpanderLaneAdapter(LaneQueryWriter):
    """Adapt one legacy expander call per round to both language writers."""

    def __init__(
        self,
        expander: Any,
        config: LibrarySearchConfig,
        *,
        language: str = "zh",
        shared: tuple[
            dict[
                int,
                tuple[
                    dict[str, tuple[str, ...]],
                    tuple[str, ...],
                    str,
                ],
            ],
            asyncio.Lock,
        ]
        | None = None,
    ) -> None:
        self.expander = expander
        self.config = config
        self.language = language
        self._cache: dict[
            int,
            tuple[
                dict[str, tuple[str, ...]],
                tuple[str, ...],
                str,
            ],
        ] = {}
        self._lock = asyncio.Lock()
        if shared is not None:
            self._cache, self._lock = shared

    def for_language(self, language: str) -> ExpanderLaneAdapter:
        """Return a lane-bound adapter sharing this adapter's per-round cache."""
        return ExpanderLaneAdapter(
            self.expander,
            self.config,
            language=language,
            shared=(self._cache, self._lock),
        )

    async def _round_result(
        self, question: QueryText, round_no: int
    ) -> tuple[
        dict[str, tuple[str, ...]],
        tuple[str, ...],
        str,
    ]:
        async with self._lock:
            cached = self._cache.get(round_no)
            if cached is not None:
                return cached
            try:
                expanded = await self.expander.expand(
                    question.text,
                    max_queries=self.config.max_queries,
                )
            except Exception as exc:
                result = (
                    {},
                    (f"writer_failed:{type(exc).__name__}",),
                    "fallback",
                )
                self._cache[round_no] = result
                return result
            splitter = SpanSplitter()
            values: dict[str, list[str]] = {"zh": [], "en": []}
            warnings = list(getattr(expanded, "warnings", ()) or ())
            for raw in getattr(expanded, "queries", ()) or ():
                candidate = QueryText(str(raw or ""), splitter=splitter)
                languages = candidate.content_languages
                if not languages:
                    target = (
                        "en"
                        if question.primary_language == "neutral"
                        else question.primary_language
                    )
                    rendered = candidate.render(target)
                    if rendered:
                        values[target].append(rendered)
                    continue
                for language in languages:
                    rendered = candidate.render(language)
                    if rendered:
                        values[language].append(rendered)
            result = (
                {
                    language: tuple(dict.fromkeys(items))
                    for language, items in values.items()
                },
                tuple(dict.fromkeys(str(value) for value in warnings)),
                str(getattr(expanded, "generation", "fallback") or "fallback"),
            )
            self._cache[round_no] = result
            return result

    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: Sequence[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
        intent: RetrievalIntent | None = None,
    ) -> LaneProposal:
        """Return this lane's share of one cached expander result."""
        del used, feedback, intent
        values, warnings, generation = await self._round_result(question, round_no)
        return LaneProposal(
            values.get(self.language, ())[: max(0, int(limit))],
            generation,
            warnings,
        )


class FtsQueryExecutor:
    """Execute one FTS query in a thread while preserving storage exceptions."""

    def __init__(
        self,
        runner: Callable[..., list[dict[str, Any]]],
        *,
        storage_dir: Any,
        per_query_limit: int,
        document_keys: list[str] | None,
        row_filter: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.runner = runner
        self.storage_dir = storage_dir
        self.per_query_limit = max(1, int(per_query_limit))
        self.document_keys = document_keys
        # Optional per-query reorder (type index); None keeps FTS order.
        self.row_filter = row_filter
        self.executed_queries: list[str] = []

    async def execute(self, query: str) -> list[dict[str, Any]]:
        """Run one query and let schema, storage, and sqlite errors propagate."""
        self.executed_queries.append(str(query))
        rows = await asyncio.to_thread(
            self.runner,
            self.storage_dir,
            queries=[str(query)],
            per_query_limit=self.per_query_limit,
            document_keys=self.document_keys,
        )
        if self.row_filter is not None:
            rows = self.row_filter(list(rows))
        return rows

class JudgeLedger:
    """Count the JEV requests, tokens and cost of figure selection under one request budget."""

    def __init__(
        self,
        judge: Any,
        *,
        request_budget: int,
        intent: RetrievalIntent | None = None,
        judge_model: str = "",
    ) -> None:
        self.judge = judge
        self.request_budget = max(0, int(request_budget))
        self.intent = intent
        self.judge_model = str(judge_model or "")
        self.requests_used = 0
        self.input_tokens = 0
        self.cost: float | None = 0.0
        self.lock = asyncio.Lock()

    async def select_figures(
        self,
        candidates: list[Any],
        *,
        query: str,
        deadline: float | None = None,
    ) -> FigureJudgeResult:
        """Select figures within the request budget."""
        async with self.lock:
            remaining = min(
                2,
                max(0, self.request_budget - self.requests_used),
            )
            if remaining <= 0:
                return self._figure_failure(
                    candidates,
                    reason="budget",
                    budget_exhausted=True,
                )
            remaining_time = (
                None
                if deadline is None
                else max(0.0, float(deadline) - time.monotonic())
            )
            if remaining_time is not None and remaining_time <= 0:
                return self._figure_failure(candidates, reason="deadline")
            selector = getattr(self.judge, "select_figures", None)
            if selector is None:
                return self._figure_failure(candidates, reason="unavailable")
            try:
                result = await self._invoke_figure_selector(
                    selector,
                    candidates,
                    query=query,
                    remaining=remaining,
                    remaining_time=remaining_time,
                )
            except TimeoutError:
                issued = self._record_issued_figure_requests(remaining)
                if issued == 0:
                    return self._figure_failure(candidates, reason="deadline")
                return self._figure_failure(
                    candidates,
                    reason="unavailable",
                    requests_used=issued,
                )
            except asyncio.CancelledError:
                self._record_issued_figure_requests(remaining)
                raise
            except (JudgeNotConfigured, JudgeUnavailable, JudgeError):
                issued = self._record_issued_figure_requests(remaining)
                return self._figure_failure(
                    candidates,
                    reason="unavailable",
                    requests_used=issued,
                    budget_exhausted=True,
                )
            except Exception:  # noqa: BLE001
                issued = self._record_issued_figure_requests(remaining)
                logger.warning("figure selection failed unexpectedly")
                return self._figure_failure(
                    candidates,
                    reason="unavailable",
                    requests_used=issued,
                )
            issued = max(
                int(getattr(result, "requests_used", 0) or 0),
                int(getattr(self.judge, "figure_requests_issued", 0) or 0),
            )
            self.requests_used += min(remaining, max(0, issued))
            self._record_usage(result)
            return result

    @staticmethod
    def _figure_failure(
        candidates: list[Any],
        *,
        reason: str,
        requests_used: int = 0,
        budget_exhausted: bool = False,
    ) -> FigureJudgeResult:
        return FigureJudgeResult(
            probabilities=[None] * len(candidates),
            requests_used=requests_used,
            budget_exhausted=budget_exhausted,
            reason=reason,
            cost=None if requests_used > 0 else 0.0,
        )

    def _record_issued_figure_requests(self, limit: int) -> int:
        issued = min(
            limit,
            max(0, int(getattr(self.judge, "figure_requests_issued", 0) or 0)),
        )
        self.requests_used += issued
        if issued > 0:
            self.cost = None
        return issued

    async def _invoke_figure_selector(
        self,
        selector: Callable[..., Any],
        candidates: list[Any],
        *,
        query: str,
        remaining: int,
        remaining_time: float | None,
    ) -> Any:
        if remaining_time is None:
            return await selector(
                query,
                candidates,
                intent=self.intent,
                max_requests=remaining,
            )
        async with asyncio.timeout(remaining_time):
            return await selector(
                query,
                candidates,
                intent=self.intent,
                max_requests=remaining,
            )

    def _record_usage(self, result: Any) -> None:
        raw_tokens = getattr(result, "input_tokens", 0)
        if isinstance(raw_tokens, (int, float)) and not isinstance(raw_tokens, bool):
            self.input_tokens += max(0, int(raw_tokens))
        value = getattr(result, "cost", None)
        if self.cost is not None:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self.cost += float(value)
            else:
                self.cost = None


@dataclass(slots=True)
class LaneState:
    """The queries one language lane ran, their hits, and its trace."""

    language: str
    used: list[LaneQuery] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    # (query text, FTS rows in returned order) per executed query.
    fts_hits: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    _query_sources: dict[str, frozenset[str]] = field(default_factory=dict)

    def add_warnings(self, warnings: Sequence[str]) -> None:
        """Append unique warnings in deterministic order."""
        for warning in warnings:
            if warning and warning not in self.warnings:
                self.warnings.append(str(warning))

    def remember_query(self, query: LaneQuery) -> LaneQuery:
        """Union provenance for a normalized query identity."""
        key = normalize_key(query.text)
        sources = self._query_sources.get(key, frozenset()) | query.sources
        self._query_sources[key] = sources
        for index, existing in enumerate(self.used):
            if normalize_key(existing.text) == key:
                merged = LaneQuery(
                    existing.language,
                    existing.text,
                    sources,
                    existing.round,
                )
                self.used[index] = merged
                return merged
        self.used.append(query)
        return query

class LanguageLane:
    """Write, check and run the full-text queries of one language."""

    def __init__(
        self,
        language: str,
        writer: LaneQueryWriter,
        question: QueryText,
        *,
        per_round_limit: int,
        intent: RetrievalIntent | None = None,
        scope_board: Any | None = None,
    ) -> None:
        self.language = str(language)
        self.writer = writer
        self.question = question
        self.per_round_limit = max(1, int(per_round_limit))
        self.intent = intent
        # Shared ``ScopeBoard`` (discipline scope per round); ``None`` = no scope.
        self.scope_board = scope_board
        self.validator = LanguageQueryValidator(language, question)
        self.isolation_guard = LaneIsolationGuard()
        self.state = LaneState(language)

    async def generate_round(
        self,
        round_no: int,
        executor: FtsQueryExecutor,
        feedback: LaneFeedback | None,
        deadline: float | None = None,
    ) -> tuple[list[LaneQuery], dict[str, set[tuple[Any, ...]]]] | None:
        """Write and run one round of queries; the hits are kept in ``state.fts_hits``.

        Returns the executed queries and their hit keys, or ``None`` when the
        lane has no new query.
        """
        source = self._source_candidate(round_no)
        candidates = [source] if source is not None else []
        kwargs: dict[str, Any] = {}
        if self.intent is not None:
            kwargs["intent"] = self.intent
        board = self.scope_board
        scoped = board is not None and bool(getattr(self.writer, "accepts_scope", False))
        if scoped:
            kwargs["scope_board"] = board
        posted = False
        try:
            proposal = await self.writer.propose(
                self.question,
                round_no=round_no,
                used=tuple(self.state.used),
                feedback=feedback,
                limit=self.per_round_limit,
                **kwargs,
            )
            if board is not None:
                # Both lanes wait for each other so a round's queries all run under the united scope.
                board.post(round_no, self.language, proposal.scope if scoped else None)
                posted = True
                await board.settle(round_no, deadline)
        finally:
            if board is not None and not posted:
                board.post(round_no, self.language, None)
        candidates.extend(self._proposal_candidates(proposal, round_no))
        selected = self._select_candidates(candidates)
        if not selected:
            return None
        query_keys = await self._execute_queries(selected, round_no, executor)
        return selected, query_keys

    def _source_candidate(self, round_no: int) -> LaneQuery | None:
        if round_no != 1 or self.writer.replaces_source_render:
            return None
        primary = self.question.primary_language
        if primary == "neutral":
            rendered = self.question.render("neutral")
        elif self.question.has_content(self.state.language):
            rendered = self.question.render(self.state.language)
        else:
            rendered = ""
        if not rendered:
            return None
        return LaneQuery(
            self.state.language,
            rendered,
            frozenset({"source"}),
            round_no,
        )

    def _proposal_candidates(
        self,
        proposal: LaneProposal,
        round_no: int,
    ) -> list[LaneQuery]:
        self.state.add_warnings(proposal.warnings)
        source = proposal.generation
        if source not in {"source", "llm", "frozen", "fallback"}:
            source = "fallback"
        candidates: list[LaneQuery] = []
        for raw in proposal.queries:
            if self.question.primary_language == "neutral":
                parsed = QueryText(str(raw))
                text = parsed.render("neutral")
            else:
                validated = self.validator.validate(raw)
                text = validated.text if validated is not None else ""
                if validated is not None:
                    self.state.add_warnings(validated.warnings)
            if text:
                candidates.append(
                    LaneQuery(
                        self.state.language,
                        text,
                        frozenset({source}),
                        round_no,
                    )
                )
        self.state.add_warnings(self.validator.warnings)
        return candidates

    def _select_candidates(self, candidates: Sequence[LaneQuery]) -> list[LaneQuery]:
        selected: list[LaneQuery] = []
        seen: set[str] = set()
        for candidate in candidates:
            if not self.isolation_guard.allows(
                candidate.text,
                self.state.language,
            ):
                self.state.add_warnings(
                    [f"isolation_guard:{self.state.language}"]
                )
                continue
            key = normalize_key(candidate.text)
            if key in seen:
                continue
            if key in self.state._query_sources:
                self.state.remember_query(candidate)
                continue
            seen.add(key)
            selected.append(self.state.remember_query(candidate))
            if len(selected) >= self.per_round_limit:
                break
        return selected

    async def _execute_queries(
        self,
        selected: Sequence[LaneQuery],
        round_no: int,
        executor: FtsQueryExecutor,
    ) -> dict[str, set[tuple[Any, ...]]]:
        entries: list[dict[str, Any]] = []
        for query in selected:
            entry = {
                "query": query.text,
                "sources": sorted(query.sources),
                "round": round_no,
                "hits": 0,
                "status": "pending",
            }
            self.state.trace.append(entry)
            entries.append(entry)
        query_keys: dict[str, set[tuple[Any, ...]]] = {}
        for index, query in enumerate(selected):
            try:
                incoming = await executor.execute(query.text)
            except asyncio.CancelledError:
                for entry in entries[index:]:
                    entry["status"] = "cancelled"
                raise
            except Exception:
                entries[index]["status"] = "failed"
                raise
            entries[index]["hits"] = len(incoming)
            entries[index]["status"] = "executed"
            self.state.fts_hits.append((query.text, list(incoming)))
            query_keys[query.text] = {
                candidate["_key"] for candidate in incoming
            }
        return query_keys


__all__ = [
    "chunk_language",
    "PoolAllocator",
    "BookLanguageQueries",
    "BookLanguageQueryWriter",
    "ExpanderLaneAdapter",
    "FtsQueryExecutor",
    "JudgeLedger",
    "LaneFeedback",
    "LaneProposal",
    "LaneQuery",
    "LaneQueryWriter",
    "LaneState",
    "LanguageLane",
    "LLMLaneQueryWriter",
    "QueryFeedback",
    "SourceLaneQueryWriter",
]
