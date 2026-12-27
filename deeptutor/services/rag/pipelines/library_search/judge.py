"""JEV scoring client used by library_search Q-GATE and reranking.

The key is read from the environment variable named by
``LibrarySearchConfig.jev_api_key_env`` at request time. It is placed only in the
Authorization header; exception text, logs, and results carry no key.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
import math
import os
from typing import Any

from deeptutor.services.jev.client import (
    DEFAULT_RETRY_STATUSES,
    JevClient,
    JevTransportError,
)
from deeptutor.services.jev.cooldown import shared_cooldown
from deeptutor.services.jev_thresholds import JevThresholds
from deeptutor.services.rag.pipelines.library_search.fulltext_index.tokenizer import tokenize

from .config import LibrarySearchConfig
from .intent import ChunkType, RetrievalIntent
from .prompt_pack import LibrarySearchPrompts

_MAX_ATTEMPTS = 3
_QUERY_CHARS = 800
_CANDIDATE_CHARS = 700
_STATE_CHARS = 4000
# A candidate that starts with this mark carries its book's title and discipline in brackets.
BOOK_MARK = "[书名："


class TypeQuestionBuilder:
    """Build choice-relative or per-label noul questions for candidates."""

    #: Chunk labels are the wire protocol (the answer is one of them), so the
    #: Python enum owns them. YAML only supplies stable ASCII text ids.
    _TEXT_IDS: dict[str, str] = {
        ChunkType.DEFINITION: "definition",
        ChunkType.THEOREM_STATEMENT: "theorem_statement",
        ChunkType.PROOF: "proof",
        ChunkType.EXAMPLE: "example",
        ChunkType.APPLICATION: "application",
        ChunkType.EXERCISE: "exercise",
        ChunkType.FIGURE: "figure",
        ChunkType.OTHER: "other",
    }

    @classmethod
    def _criteria(cls, name: str) -> dict[str, str]:
        texts = LibrarySearchPrompts.mapping("judge_type", name)
        return {
            label: LibrarySearchPrompts.item_text(texts, text_id, f"judge_type.{name}")
            for label, text_id in cls._TEXT_IDS.items()
        }

    def build(
        self,
        indexes: Sequence[int],
        scheme: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        prompts = LibrarySearchPrompts.section("judge_type")
        if scheme is None:
            return {
                f"type{index}": {
                    "type": "choice",
                    "instructions": prompts["choice_question"],
                    "criteria": self._criteria("descriptions"),
                }
                for index in indexes
            }
        if scheme == "choice_rel":
            return {
                f"type{index}": {
                    "type": "choice",
                    "instructions": prompts["choice_question"],
                    "criteria": self._criteria("definitions"),
                }
                for index in indexes
            }
        if scheme == "noul":
            definitions = self._criteria("definitions")
            questions: dict[str, dict[str, Any]] = {}
            for index in indexes:
                for label_index, label in enumerate(ChunkType.ALL):
                    questions[f"noul{index}_{label_index}"] = {
                        "type": "noul",
                        "instructions": LibrarySearchPrompts.render(
                            prompts["noul_question"],
                            index=index,
                            label=label,
                            definition=definitions[label],
                        ),
                    }
            return questions
        raise ValueError("unsupported chunk type scheme")


@dataclass(frozen=True, slots=True)
class TypeLabelDecision:
    """Confidence-ordered labels for one candidate."""

    labels: list[str]
    confidences: list[float] = field(default_factory=list)


class TypeAnswerParser:
    """Parse valid multi-label JEV answers without failing the search."""

    _LABEL_ORDER = {label: index for index, label in enumerate(ChunkType.ALL)}

    @staticmethod
    def _probability(value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            probability = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if probability != probability or probability in {float("inf"), float("-inf")}:
            return None
        if not 0.0 <= probability <= 1.0:
            return None
        return probability

    @classmethod
    def _ordered(
        cls,
        values: Sequence[tuple[str, float]],
    ) -> list[str]:
        ordered = sorted(
            values,
            key=lambda item: (-item[1], cls._LABEL_ORDER[item[0]]),
        )
        return [label for label, _probability in ordered]

    def _choice_labels(
        self,
        answer: Any,
        threshold: float,
    ) -> TypeLabelDecision:
        if not isinstance(answer, dict):
            return TypeLabelDecision([])
        probabilities = answer.get("probabilities")
        scored: list[tuple[str, float]] = []
        if isinstance(probabilities, Mapping):
            for label, raw_probability in probabilities.items():
                probability = self._probability(raw_probability)
                if ChunkType.is_valid(label) and probability is not None:
                    scored.append((str(label), probability))
        if scored:
            maximum = max(probability for _label, probability in scored)
            selected = [
                (label, probability)
                for label, probability in scored
                if probability >= threshold * maximum
            ]
            selected.sort(key=lambda item: (-item[1], self._LABEL_ORDER[item[0]]))
            return TypeLabelDecision(
                [label for label, _probability in selected],
                [probability for _label, probability in selected],
            )
        choice = answer.get("choice")
        if ChunkType.is_valid(choice):
            return TypeLabelDecision([str(choice)], [1.0])
        return TypeLabelDecision([])

    def _noul_labels(
        self,
        answers: Mapping[str, Any],
        index: int,
        threshold: float,
    ) -> TypeLabelDecision:
        scored: list[tuple[str, float]] = []
        has_valid_answer = False
        for label_index, label in enumerate(ChunkType.ALL):
            answer = answers.get(f"noul{index}_{label_index}")
            raw_probability = (
                answer.get("noul") if isinstance(answer, dict) else None
            )
            probability = self._probability(raw_probability)
            if probability is not None:
                has_valid_answer = True
            scored.append((label, 0.0 if probability is None else probability))
        selected = [
            (label, probability)
            for label, probability in scored
            if probability >= threshold
        ]
        if not selected:
            if not has_valid_answer:
                return TypeLabelDecision([])
            maximum = max(probability for _label, probability in scored)
            selected = [
                next(
                    (label, probability)
                    for label, probability in scored
                    if probability == maximum
                )
            ]
        selected.sort(key=lambda item: (-item[1], self._LABEL_ORDER[item[0]]))
        return TypeLabelDecision(
            [label for label, _probability in selected],
            [probability for _label, probability in selected],
        )

    def parse_labels(
        self,
        answers: Mapping[str, Any],
        indexes: Sequence[int],
        *,
        scheme: str,
        threshold: float,
    ) -> dict[int, TypeLabelDecision]:
        parsed: dict[int, TypeLabelDecision] = {}
        for index in indexes:
            normalized_index = int(index)
            if scheme == "choice_rel":
                decision = self._choice_labels(
                    answers.get(f"type{normalized_index}"),
                    float(threshold),
                )
            elif scheme == "noul":
                decision = self._noul_labels(
                    answers,
                    normalized_index,
                    float(threshold),
                )
            else:
                decision = TypeLabelDecision([])
            parsed[normalized_index] = self._without_exclusive_other(decision)
        return parsed

    @staticmethod
    def _without_exclusive_other(
        decision: TypeLabelDecision,
    ) -> TypeLabelDecision:
        pairs = [
            (
                label,
                decision.confidences[index]
                if index < len(decision.confidences)
                else 0.0,
            )
            for index, label in enumerate(decision.labels)
        ]
        if (
            ChunkType.OTHER not in decision.labels
            or len(pairs) <= 1
        ):
            return decision
        filtered = [
            (label, confidence)
            for label, confidence in pairs
            if label != ChunkType.OTHER
        ]
        return TypeLabelDecision(
            [label for label, _confidence in filtered],
            [confidence for _label, confidence in filtered],
        )

    def parse(
        self,
        answers: Mapping[str, Any],
        indexes: Sequence[int],
    ) -> dict[int, str | None]:
        parsed: dict[int, str | None] = {}
        for index in indexes:
            answer = answers.get(f"type{index}")
            choice = answer.get("choice") if isinstance(answer, dict) else None
            parsed[int(index)] = str(choice) if ChunkType.is_valid(choice) else None
        return parsed


class JudgeError(RuntimeError):
    """Safe, classified judge failure."""

    category = "judge_error"

    def __init__(
        self,
        message: str,
        *,
        requests_used: int = 0,
        budget_exhausted: bool = False,
        partial_scores: list[float | None] | None = None,
    ) -> None:
        super().__init__(message)
        self.requests_used = max(0, int(requests_used))
        self.budget_exhausted = bool(budget_exhausted)
        self.partial_scores = (
            list(partial_scores) if partial_scores is not None else None
        )


class JudgeNotConfigured(JudgeError):
    category = "judge_not_configured"


class JudgeUnavailable(JudgeError):
    category = "judge_unavailable"


@dataclass(frozen=True, slots=True)
class JudgeResult:
    scores: list[float | None]
    requests_used: int = 0
    budget_exhausted: bool = False
    types: list[str | None] = field(default_factory=list)
    labels: list[list[str]] = field(default_factory=list)
    input_tokens: int = 0
    cost: float | None = 0.0

    @property
    def numeric_count(self) -> int:
        return sum(score is not None for score in self.scores)


@dataclass(frozen=True, slots=True)
class FigureJudgeResult:
    """Text-only figure selection probabilities and request accounting."""

    probabilities: list[float | None]
    requests_used: int = 0
    budget_exhausted: bool = False
    complete: bool = False
    reason: str | None = None
    image_fallbacks: int = 0
    input_tokens: int = 0
    cost: float | None = None


class FigureJudgeRequestBuilder:
    """Build at most two compact text-only figure selection batches."""

    STATE_CHARS = 4000
    EVIDENCE_CHARS = 500
    SHORT_CAPTION_CHARS = 20

    @classmethod
    def state_limit(cls) -> int:
        """Builder room left after the transport adds its state notice."""
        return LibrarySearchPrompts.state_budget(cls.STATE_CHARS)

    @classmethod
    def caption_class(cls, candidate: Any) -> str:
        caption = "".join(str(candidate.caption or "").split())
        if not caption:
            return "none"
        if len(caption) < cls.SHORT_CAPTION_CHARS:
            return "short"
        return "captioned"

    @classmethod
    def _evidence(cls, candidate: Any, limit: int | None = None) -> str:
        prompts = LibrarySearchPrompts.section("judge_figure")
        caption = " ".join(str(candidate.caption or "").split())
        context = " ".join(str(candidate.page_context or "").split())
        if not caption:
            text = context
        elif cls.caption_class(candidate) == "short" and context:
            text = LibrarySearchPrompts.render(
                prompts["short_caption_context"],
                caption=caption,
                context=context,
            )
        else:
            text = caption
        text = text or prompts["no_evidence"]
        maximum = cls.EVIDENCE_CHARS if limit is None else max(1, int(limit))
        if len(text) > maximum:
            text = text[: maximum - 1].rstrip() + "…"
        return text

    @classmethod
    def _header(cls, query: str, intent: RetrievalIntent | None) -> str:
        prompts = LibrarySearchPrompts.candidate_header()
        lines = [
            LibrarySearchPrompts.render(
                prompts["goal"],
                query=" ".join(str(query or "").split())[:800],
            )
        ]
        if intent is not None:
            lines.append(
                LibrarySearchPrompts.render(
                    prompts["intent"],
                    intent=intent.intent_text or intent.intent_id,
                )
            )
            lines.append(
                LibrarySearchPrompts.render(
                    prompts["types"],
                    types="、".join(intent.required_types) if intent.required_types else prompts["no_types"],
                )
            )
        return "\n".join(lines)

    @classmethod
    def build(
        cls,
        query: str,
        candidates: Sequence[Any],
        intent: RetrievalIntent | None,
    ) -> list[tuple[str, dict[int, Any]]]:
        values = list(candidates)
        if not values:
            return []
        split = (len(values) + 1) // 2 if len(values) > 6 else len(values)
        chunks = [
            list(enumerate(values[:split], 1)),
            list(enumerate(values[split:], split + 1)),
        ]
        header = cls._header(query, intent)
        batches: list[tuple[str, dict[int, Any]]] = []
        prompts = LibrarySearchPrompts.section("judge_figure")
        header_prompts = LibrarySearchPrompts.candidate_header()
        candidates_header = LibrarySearchPrompts.render(
            header_prompts["candidates_header"],
            label="候选插图",
        )
        for chunk in chunks:
            if not chunk:
                continue
            lines = [header, "", candidates_header]
            for index, candidate in chunk:
                lines.append(
                    LibrarySearchPrompts.render(
                        prompts["candidate"],
                        index=index,
                        kind=candidate.visual_kind,
                        evidence=cls._evidence(candidate),
                    )
                )
            state = "\n".join(lines)
            if len(state) > cls.state_limit():
                overflow = len(state) - cls.state_limit()
                clip = max(80, cls.EVIDENCE_CHARS - overflow // max(1, len(chunk)) - 2)
                lines = [header, "", candidates_header]
                for index, candidate in chunk:
                    lines.append(
                        LibrarySearchPrompts.render(
                            prompts["candidate"],
                            index=index,
                            kind=candidate.visual_kind,
                            evidence=cls._evidence(candidate, clip),
                        )
                    )
                state = "\n".join(lines)
            batches.append((state, dict(chunk)))
        return batches

    @staticmethod
    def questions(indexes: Sequence[int]) -> dict[str, dict[str, Any]]:
        prompts = LibrarySearchPrompts.section("judge_figure")
        return {
            f"fig{index}": {
                "type": "noul",
                "instructions": LibrarySearchPrompts.render(prompts["question"], index=index),
            }
            for index in indexes
        }


def _round_score(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        score = float(value)
    except (TypeError, ValueError):
        return None
    if score != score:  # NaN
        return None
    return max(0.0, min(3.0, round(score, 3)))


class JevJudge:
    """Budgeted scoring client that only windows candidates too large for one state."""

    def __init__(
        self,
        config: LibrarySearchConfig,
        *,
        environ: Mapping[str, str] | None = None,
        candidate_text_chars: int | None = None,
    ) -> None:
        if candidate_text_chars is not None and (
            isinstance(candidate_text_chars, bool)
            or not isinstance(candidate_text_chars, int)
            or candidate_text_chars <= 0
        ):
            raise ValueError("candidate_text_chars must be a positive integer or None")
        self.config = config
        self._environ = environ
        self.candidate_text_chars = candidate_text_chars
        self.figure_requests_issued = 0
        self.requests_issued = 0
        self._vision_plan: Any | None = None

    @classmethod
    def _state_limit(cls) -> int:
        """Builder room left after the transport adds its state notice."""
        return LibrarySearchPrompts.state_budget(_STATE_CHARS)

    def _env(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    def _count_attempt(self, counter: str) -> None:
        setattr(self, counter, int(getattr(self, counter, 0) or 0) + 1)

    def is_configured(self) -> bool:
        return self.config.is_configured(self._env())

    def _client(self, env: Mapping[str, str]) -> JevClient:
        return JevClient.from_config(
            self.config, environ=env, cooldown=shared_cooldown(self.config.jev_url)
        )

    def set_vision_plan(self, vision_plan: Any | None) -> None:
        """Attach the next figure-selection image plan to this client."""
        self._vision_plan = vision_plan

    @staticmethod
    def _normalize_query(query: str) -> str:
        return " ".join(str(query or "").split())[:_QUERY_CHARS]

    @staticmethod
    def _normalize_candidate(
        candidate: str,
        limit: int | None = None,
    ) -> str:
        text = " ".join(str(candidate or "").split())
        return text if limit is None else text[:limit]

    @staticmethod
    def _query_hit_start(query: str, candidate: str) -> int:
        folded = candidate.casefold()
        positions = [
            position
            for token in tokenize(query)
            if (position := folded.find(token.casefold())) >= 0
        ]
        return min(positions) if positions else 0

    @classmethod
    def _fit_candidate(
        cls,
        query: str,
        candidate: str,
        intent: RetrievalIntent | None,
        candidate_text_chars: int | None,
    ) -> str:
        normalized = cls._normalize_candidate(candidate, candidate_text_chars)
        empty_state_chars = len(
            cls._state(
                query,
                [""],
                intent,
                candidate_text_chars,
            )
        )
        available = cls._state_limit() - empty_state_chars
        if len(normalized) <= available:
            return normalized
        if available <= 0:
            return ""
        header = ""
        if normalized.startswith(BOOK_MARK) and (cut := normalized.find("] ")) > 0:
            # The book title and discipline stay; only the chunk text is windowed.
            header, normalized = normalized[: cut + 2], normalized[cut + 2 :]
            available -= len(header)
            if available <= 0:
                return header[: cls._state_limit() - empty_state_chars]
        center = cls._query_hit_start(query, normalized)
        start = max(0, center - available // 2)
        end = min(len(normalized), start + available)
        start = max(0, end - available)
        return header + normalized[start:end]

    @classmethod
    def _state(
        cls,
        query: str,
        candidates: list[str],
        intent: RetrievalIntent | None = None,
        candidate_text_chars: int | None = None,
    ) -> str:
        prompts = LibrarySearchPrompts.section("judge_state")
        header = LibrarySearchPrompts.candidate_header()
        lines = [
            LibrarySearchPrompts.render(header["goal"], query=cls._normalize_query(query)),
        ]
        if intent is not None:
            lines.extend(
                [
                    LibrarySearchPrompts.render(
                        header["intent"],
                        intent=intent.intent_text or intent.intent_id,
                    ),
                    LibrarySearchPrompts.render(
                        header["types"],
                        types="、".join(intent.required_types) if intent.required_types else header["no_types"],
                    ),
                ]
            )
        lines.extend(
            [
                "",
                LibrarySearchPrompts.render(header["candidates_header"], label="候选资料"),
            ]
        )
        for index, candidate in enumerate(candidates, 1):
            text = cls._normalize_candidate(candidate, candidate_text_chars)
            lines.append(LibrarySearchPrompts.render(prompts["candidate"], index=index, text=text))
        return "\n".join(lines)

    @classmethod
    def _batch_slices(
        cls,
        query: str,
        candidates: list[str],
        *,
        intent: RetrievalIntent | None = None,
        type_flags: Sequence[bool] | None = None,
        candidate_text_chars: int | None = None,
    ) -> list[tuple[list[str], list[bool]]]:
        flags = (
            [False] * len(candidates)
            if intent is None
            else list(type_flags or [False] * len(candidates))
        )
        if len(flags) != len(candidates):
            flags = [False] * len(candidates)
        batches: list[tuple[list[str], list[bool]]] = []
        current: list[str] = []
        current_flags: list[bool] = []
        for candidate, flag in zip(candidates, flags, strict=True):
            normalized = cls._fit_candidate(
                query,
                candidate,
                intent,
                candidate_text_chars,
            )
            trial = [*current, normalized]
            if current and len(
                cls._state(
                    query,
                    trial,
                    intent,
                    candidate_text_chars,
                )
            ) > cls._state_limit():
                batches.append((current, current_flags))
                current = [normalized]
                current_flags = [bool(flag)]
            else:
                current = trial
                current_flags.append(bool(flag))
        if current:
            batches.append((current, current_flags))
        for batch, _batch_flags in batches:
            if len(
                cls._state(
                    query,
                    batch,
                    intent,
                    candidate_text_chars,
                )
            ) > cls._state_limit():
                raise ValueError("A JEV candidate batch exceeded the 4000-character state limit")
        return batches

    @classmethod
    def batch_candidates(
        cls,
        query: str,
        candidates: list[str],
        intent: RetrievalIntent | None = None,
        type_flags: Sequence[bool] | None = None,
    ) -> list[list[str]]:
        """Greedily split candidates so every batch state stays within 4000 chars."""
        return [
            batch
            for batch, _flags in cls._batch_slices(
                query,
                candidates,
                intent=intent,
                type_flags=type_flags,
            )
        ]

    @staticmethod
    def _questions(
        count: int,
        type_flags: Sequence[bool] | None = None,
        scheme: str = "choice_rel",
        labelled: bool = False,
    ) -> dict[str, dict[str, Any]]:
        prompts = LibrarySearchPrompts.section("judge_score")
        instruction = prompts["instruction"]
        if labelled:
            instruction += prompts["labelled_suffix"]
        questions = {
            f"item{index}": {
                "type": "score",
                "instructions": LibrarySearchPrompts.render(
                    prompts["question"],
                    index=index,
                    instruction=instruction,
                ),
                "criteria": list(prompts["criteria"]),
            }
            for index in range(1, max(0, int(count)) + 1)
        }
        flags = list(type_flags or [])
        questions.update(
            TypeQuestionBuilder().build(
                [
                    index
                    for index in range(1, max(0, int(count)) + 1)
                    if index <= len(flags) and flags[index - 1]
                ],
                scheme,
            )
        )
        return questions

    def _candidate_body(
        self,
        query: str,
        candidates: list[str],
        type_flags: list[bool],
        intent: RetrievalIntent | None,
        candidate_text_chars: int | None = None,
    ) -> dict[str, Any]:
        """One scoring request: the state and every question built from the same candidate batch."""
        return {
            "model": self.config.jev_model,
            "state": self._state(
                query,
                candidates,
                intent,
                candidate_text_chars,
            ),
            "questions": self._questions(
                len(candidates),
                type_flags,
                self.config.type_scheme,
                any(str(text).startswith(BOOK_MARK) for text in candidates),
            ),
        }

    @staticmethod
    def _parse(
        payload: Any,
        count: int,
        type_flags: Sequence[bool] | None = None,
        *,
        scheme: str = "choice_rel",
        threshold: float = JevThresholds.TYPE_PARSE_DEFAULT_PROBABILITY,
    ) -> JudgeResult:
        if not isinstance(payload, dict) or not isinstance(payload.get("answers"), dict):
            raise JudgeUnavailable("JEV response did not contain an answers object")
        answers = payload["answers"]
        scores: list[float | None] = []
        for index in range(1, count + 1):
            answer = answers.get(f"item{index}")
            if not isinstance(answer, dict):
                scores.append(None)
                continue
            scores.append(_round_score(answer.get("score")))
        flags = list(type_flags or [False] * count)
        type_indexes = [
            index
            for index in range(1, count + 1)
            if index <= len(flags) and flags[index - 1]
        ]
        decisions = TypeAnswerParser().parse_labels(
            answers,
            type_indexes,
            scheme=scheme,
            threshold=threshold,
        )
        labels = [
            list(decisions[index].labels) if index in decisions else []
            for index in range(1, count + 1)
        ]
        types = [values[0] if values else None for values in labels]
        input_tokens, cost = JevJudge._usage(payload)
        return JudgeResult(
            scores,
            types=types,
            labels=labels,
            input_tokens=input_tokens,
            cost=cost,
        )

    @staticmethod
    def _usage(payload: Mapping[str, Any]) -> tuple[int, float | None]:
        usage = payload.get("usage")
        if not isinstance(usage, Mapping):
            return 0, None
        raw_tokens = usage.get("input_tokens")
        input_tokens = (
            max(0, int(raw_tokens))
            if isinstance(raw_tokens, (int, float))
            and not isinstance(raw_tokens, bool)
            else 0
        )
        raw_cost = usage.get("cost")
        cost = (
            max(0.0, float(raw_cost))
            if isinstance(raw_cost, (int, float))
            and not isinstance(raw_cost, bool)
            and math.isfinite(float(raw_cost))
            else None
        )
        return input_tokens, cost

    async def score(
        self,
        query: str,
        candidates: list[str],
        *,
        max_requests: int | None = None,
        intent: RetrievalIntent | None = None,
        type_flags: Sequence[bool] | None = None,
    ) -> JudgeResult:
        """Score candidates in complete batches under one physical-request budget."""
        self.requests_issued = 0
        env = self._env()
        if not self.config.jev_url or not self.config.jev_api_key(env):
            raise JudgeNotConfigured("JEV endpoint or key environment variable is not configured")
        batches = self._batch_slices(
            query,
            candidates,
            intent=intent,
            type_flags=type_flags,
            candidate_text_chars=self.candidate_text_chars,
        )
        if not batches:
            return JudgeResult([])
        remaining = (
            self.config.qgate_max_calls
            if max_requests is None
            else max(0, min(int(max_requests), self.config.qgate_max_calls))
        )
        scores: list[float | None] = []
        types: list[str | None] = []
        labels: list[list[str]] = []
        requests_used = 0
        input_tokens = 0
        cost: float | None = 0.0
        budget_exhausted = False
        async with self._client(env) as client:
            for batch, batch_flags in batches:
                if remaining <= 0:
                    scores.extend([None] * len(batch))
                    types.extend([None] * len(batch))
                    labels.extend([[] for _candidate in batch])
                    budget_exhausted = True
                    continue
                try:
                    batch_result, attempts, exhausted = await self._score_batch(
                        client,
                        query=query,
                        candidates=batch,
                        type_flags=batch_flags,
                        intent=intent,
                        max_requests=remaining,
                        candidate_text_chars=self.candidate_text_chars,
                    )
                except JudgeUnavailable as exc:
                    failed_attempts = max(0, int(exc.requests_used))
                    scores.extend([None] * (len(candidates) - len(scores)))
                    types.extend([None] * (len(candidates) - len(types)))
                    labels.extend(
                        [[] for _candidate in range(len(candidates) - len(labels))]
                    )
                    raise JudgeUnavailable(
                        str(exc),
                        requests_used=requests_used + failed_attempts,
                        budget_exhausted=exc.budget_exhausted,
                        partial_scores=scores,
                    ) from None
                scores.extend(batch_result.scores)
                types.extend(batch_result.types)
                labels.extend(batch_result.labels)
                input_tokens += batch_result.input_tokens
                if cost is not None:
                    if batch_result.cost is None:
                        cost = None
                    else:
                        cost += batch_result.cost
                requests_used += attempts
                remaining -= attempts
                budget_exhausted = budget_exhausted or exhausted
        return JudgeResult(
            scores,
            requests_used=requests_used,
            budget_exhausted=budget_exhausted,
            types=types,
            labels=labels,
            input_tokens=input_tokens,
            cost=cost,
        )

    @staticmethod
    def _figure_probability(value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            probability = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(probability) or not 0.0 <= probability <= 1.0:
            return None
        return probability

    async def select_figures(
        self,
        query: str,
        candidates: Sequence[Any],
        *,
        intent: RetrievalIntent | None = None,
        max_requests: int = 2,
    ) -> FigureJudgeResult:
        """Ask one noul question per figure over at most two physical requests."""
        self.figure_requests_issued = 0
        vision_plan = self._vision_plan
        self._vision_plan = None
        env = self._env()
        if not self.config.jev_url or not self.config.jev_api_key(env):
            raise JudgeNotConfigured(
                "JEV endpoint or key environment variable is not configured"
            )
        remaining = max(0, min(int(max_requests), 2))
        if vision_plan is None:
            batches = FigureJudgeRequestBuilder.build(query, candidates, intent)
            image_batches = [
                (state, indexed, {})
                for state, indexed in batches
            ]
            image_fallbacks = 0
        else:
            selected_plan_batches = (
                vision_plan.batches
                if remaining >= 2
                else (
                    (vision_plan.single_batch,)
                    if vision_plan.single_batch is not None
                    else vision_plan.batches[:1]
                )
            )
            image_batches = [
                (
                    batch.state,
                    {
                        index: candidates[index - 1]
                        for index in batch.indexes
                    },
                    batch.assets,
                )
                for batch in selected_plan_batches
            ]
            image_fallbacks = int(
                (
                    vision_plan.image_fallbacks
                    if remaining >= 2
                    else vision_plan.single_fallbacks
                )
                or 0
            )
        probabilities: list[float | None] = [None] * len(candidates)
        requests_used = 0
        input_tokens = 0
        cost: float | None = 0.0
        complete = True
        failure_reason: str | None = None
        payload: Any
        batch_reason: str | None
        async with self._client(env) as client:
            for state, indexed, assets in image_batches:
                if remaining <= 0:
                    complete = False
                    failure_reason = "budget"
                    break
                body = {
                    "model": self.config.jev_model,
                    "state": state,
                    "questions": FigureJudgeRequestBuilder.questions(
                        sorted(indexed)
                    ),
                }
                if assets:
                    body["assets"] = dict(assets)
                request_headers = (
                    {"TypeSafe-Danger-Zone-Images": "true"} if assets else None
                )
                try:
                    posted = await client.post(
                        body,
                        headers=request_headers,
                        attempts=min(_MAX_ATTEMPTS, remaining),
                        retry_delays=(0.5, 1.0),
                        attempt_timeout=self.config.judge_timeout_seconds,
                        on_attempt=lambda: self._count_attempt(
                            "figure_requests_issued"
                        ),
                    )
                except JevTransportError as exc:
                    requests_used += exc.attempts
                    remaining -= exc.attempts
                    # The old per-attempt client left ``payload`` None here: no answers, no
                    # usage, and an unpriced batch. The caller must see the same verdict.
                    complete = False
                    failure_reason = "unavailable"
                    if exc.attempts:  # a request skipped during a cooldown costs nothing
                        cost = None
                    break
                attempts = posted.attempts
                requests_used += attempts
                response = posted.response
                remaining -= attempts
                payload = None
                batch_reason = None
                if not 200 <= response.status_code < 300:
                    batch_reason = "unavailable"
                else:
                    try:
                        payload = response.json()
                    except (ValueError, json.JSONDecodeError):
                        payload = None
                        batch_reason = "unavailable"
                usage = (
                    payload.get("usage")
                    if isinstance(payload, dict)
                    else None
                )
                if isinstance(usage, Mapping):
                    raw_tokens = usage.get("input_tokens")
                    if isinstance(raw_tokens, (int, float)) and not isinstance(
                        raw_tokens,
                        bool,
                    ):
                        input_tokens += max(0, int(raw_tokens))
                    raw_cost = usage.get("cost")
                    if cost is not None:
                        if isinstance(raw_cost, (int, float)) and not isinstance(
                            raw_cost,
                            bool,
                        ):
                            cost += float(raw_cost)
                        else:
                            cost = None
                elif cost is not None:
                    cost = None
                answers = (
                    payload.get("answers")
                    if isinstance(payload, dict)
                    else None
                )
                if not isinstance(answers, dict):
                    complete = False
                    failure_reason = batch_reason or "unavailable"
                    break
                batch_complete = True
                for index in sorted(indexed):
                    answer = answers.get(f"fig{index}")
                    probability = self._figure_probability(
                        answer.get("noul")
                        if isinstance(answer, dict)
                        else None
                    )
                    probabilities[index - 1] = probability
                    batch_complete = batch_complete and probability is not None
                if not batch_complete:
                    complete = False
                    failure_reason = "unavailable"
                    break
        return FigureJudgeResult(
            probabilities=probabilities,
            requests_used=requests_used,
            budget_exhausted=requests_used >= 2 or remaining <= 0,
            complete=complete,
            reason=None if complete else (failure_reason or "unavailable"),
            image_fallbacks=image_fallbacks,
            input_tokens=input_tokens,
            cost=cost,
        )

    async def _score_batch(
        self,
        client: JevClient,
        *,
        query: str,
        candidates: list[str],
        type_flags: list[bool],
        intent: RetrievalIntent | None,
        max_requests: int,
        candidate_text_chars: int | None = None,
    ) -> tuple[JudgeResult, int, bool]:
        body = self._candidate_body(query, candidates, type_flags, intent, candidate_text_chars)
        if max_requests <= 0:
            return (
                JudgeResult(
                    [None] * len(candidates),
                    labels=[[] for _candidate in candidates],
                    cost=None,
                ),
                0,
                True,
            )
        try:
            posted = await client.post(
                body,
                attempts=min(_MAX_ATTEMPTS, max_requests),
                retry_delays=(0.5, 1.0),
                attempt_timeout=self.config.judge_timeout_seconds,
                on_attempt=lambda: self._count_attempt("requests_issued"),
            )
        except JevTransportError as exc:
            last_error = {
                "timeout": "JEV request timed out",
                "transport": "JEV transport failed",
            }.get(exc.kind, "JEV HTTP request failed")
            if exc.attempts >= max_requests:
                return (
                    JudgeResult(
                        [None] * len(candidates),
                        labels=[[] for _candidate in candidates],
                        cost=None,
                    ),
                    exc.attempts,
                    True,
                )
            raise JudgeUnavailable(
                last_error,
                requests_used=exc.attempts,
            ) from None

        attempts = posted.attempts
        response = posted.response
        if not 200 <= response.status_code < 300:
            # Only a retryable status becomes a budget-exhausted "no verdict";
            # a 4xx is fatal whether or not the budget happens to end here.
            if response.status_code in DEFAULT_RETRY_STATUSES and attempts >= max_requests:
                return (
                    JudgeResult(
                        [None] * len(candidates),
                        labels=[[] for _candidate in candidates],
                        cost=None,
                    ),
                    attempts,
                    True,
                )
            raise JudgeUnavailable(
                f"JEV returned HTTP {response.status_code}",
                requests_used=attempts,
            )
        try:
            payload = response.json()
        except (ValueError, json.JSONDecodeError):
            raise JudgeUnavailable(
                "JEV returned malformed JSON",
                requests_used=attempts,
            ) from None
        try:
            parsed = self._parse(
                payload,
                len(candidates),
                type_flags,
                scheme=self.config.type_scheme,
                threshold=self.config.type_threshold,
            )
        except JudgeUnavailable as exc:
            raise JudgeUnavailable(
                str(exc),
                requests_used=attempts,
            ) from None
        return parsed, attempts, False


__all__ = [
    "BOOK_MARK",
    "FigureJudgeRequestBuilder",
    "FigureJudgeResult",
    "JudgeError",
    "JudgeNotConfigured",
    "JudgeResult",
    "JudgeUnavailable",
    "JevJudge",
    "TypeAnswerParser",
    "TypeLabelDecision",
    "TypeQuestionBuilder",
]
