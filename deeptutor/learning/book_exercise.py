# MIT-licensed project file (not derived from DeepTutor sources).
"""Pose one practice question from the course's own book exercises.

Practice comes from exercises that already exist in the course's registered question sources. Those exercises are
not searched for per request: :mod:`deeptutor.learning.exercise_index` extracts every source's exercise blocks once
(LLM-written regex rules, code self-check, cache in the question bank). ``BookExercisePicker`` only:

1. asks JEV **once** (``choice``) which unit of the sources' chapter trees the request belongs to;
2. reads that unit's cached problem list; a unit that is ``needs_review`` or has no exercises is "nothing
   configured" (the student is told 「本节暂无配置好的练习题」) and there is **no** fall-back to full-text search;
3. picks the problem whose cached difficulty is nearest the learner's target level;
4. builds a :class:`~deeptutor.learning.models.PendingQuestion` whose stem is the exercise verbatim and whose answer
   (the cached number-to-answer match) lives only in ``expected_answer``.

Injections keep this module free of I/O policy: the JEV client (an async callable ``body -> response``, the shape
``fill_blank_jev`` uses), the source and index readers, the fingerprint reader and the stale-index callback. The
target level comes from ``target_level_for(kp) -> int`` (the Elo target in production).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import random
import re
import time
from typing import Any, Protocol, runtime_checkable
import uuid

from deeptutor.learning.models import PendingOption, PendingQuestion
from deeptutor.learning.prompts import LearningPrompts, PromptValue
from deeptutor.services.jev.config import JevConfig

logger = logging.getLogger(__name__)

#: A JEV callable: one request body in, one response object out (``fill_blank_jev``'s client shape).
JevCaller = Callable[[dict[str, Any]], Awaitable[Mapping[str, Any]]]

#: ``PendingQuestion.provenance["source_type"]`` of a card posed from a book exercise.
SOURCE_TYPE = "book_exercise"


class BookExerciseConfig:
    """Every threshold and limit of the picker, in one place."""

    STEM_CHARS = 1200
    MIN_LEVEL = 1
    MAX_LEVEL = 5
    #: Used when JEV gives no usable difficulty for a problem.
    FALLBACK_LEVEL = 3
    #: Default ``target_level_for``: the middle of the scale until the Elo target is injected.
    DEFAULT_TARGET_LEVEL = 3

    #: The pose (index read, one JEV call, card) is bounded; a slow judge yields "unavailable", never a hung turn.
    TIMEOUT_SECONDS = 20.0
    #: Options offered to the one ``choice`` question; a longer tree is cut (logged).
    MAX_CHAPTER_OPTIONS = 150
    OPTION_CHARS = 80
    NONE_OPTION = "none"

    #: Compatibility view of the five anchors; the text is loaded from the
    #: module YAML pack on access, never while this module imports.
    DIFFICULTY_ANCHORS: tuple[str, ...] = PromptValue(
        ("exercise_index_difficulty", "anchors"),
        kind="tuple",
    )

    @classmethod
    def difficulty_anchors(cls) -> tuple[str, ...]:
        """Five anchors for the 1-5 difficulty question; JEV's ``score`` is the 0-based index."""
        return cls.DIFFICULTY_ANCHORS

    #: Proof-like stems are graded as prose, never as a single expression.
    PROOF_MARKERS: tuple[str, ...] = ("证明", "求证", "试证", "prove", "show that")

    #: A fill-in slot; such an exercise is a "blank" and not the preferred written-process form.
    BLANK_MARK = re.compile(r"_{3,}")

    #: How much of a stem's opening goes into an exercise id.
    STEM_ID_CHARS = 30

    #: The picker poses one exercise; a "group" request needs two to four independent leaves.
    SUPPORTED_QUESTION_TYPES: tuple[str, ...] = ("choice", "short")
    GROUP_QUESTION_TYPE = "group"

    #: Source kinds that are exam papers: only used when ``source_policy.allow_exam_questions`` is set.
    EXAM_KINDS = frozenset({"final_exam", "postgrad_exam"})
    #: An exam paper location. ``source_policy.allow_exam_questions=False`` drops these problems.
    EXAM_MARKERS: tuple[str, ...] = (
        "试卷",
        "考试",
        "测验",
        "期中",
        "期末",
        "模拟题",
        "真题",
        "exam",
        "midterm",
        "final exam",
    )
    EXAM_HEADING_CHARS = 40


@dataclass(frozen=True, slots=True)
class ExerciseSource:
    """One registered question source the picker may use (an enabled, non-restricted ``qb_sources`` row)."""

    source_id: str
    kb_name: str
    document_key: str
    solution_kb_name: str = ""
    solution_document_key: str = ""
    #: Inclusive 0-based page ranges of the answers printed inside the question book.
    answer_pages: tuple[tuple[int, int], ...] = ()
    #: The administrator ticked 「该书练习含答案」.
    include_answers: bool = False
    #: ``{chapter_key: (start, end)}`` page spans registered for the book (kept; the chapter tree is authoritative).
    chapter_spans: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    name: str = ""
    kind: str = "textbook"

    @property
    def has_solution_book(self) -> bool:
        return bool(self.solution_kb_name and self.solution_document_key)

    @property
    def can_hold_answers(self) -> bool:
        """Is there any registered place to look for this source's answers?"""
        return self.has_solution_book or self.include_answers


@runtime_checkable
class ExerciseSourceReader(Protocol):
    """Registered exercise sources of the course's knowledge bases."""

    def read(self, kb_names: Sequence[str]) -> Sequence[ExerciseSource]: ...


@runtime_checkable
class ExerciseIndexReader(Protocol):
    """The cached exercise index: headers with their chapter lists, and one chapter's problems."""

    def index(self, source_ids: Sequence[str]) -> Mapping[str, Mapping[str, Any]]: ...

    def problems(self, source_id: str, chapter_key: str) -> Sequence[Mapping[str, Any]]: ...


@runtime_checkable
class BookFingerprints(Protocol):
    """The current OCR fingerprint of an indexed document (``None`` when it is not indexed)."""

    def fingerprint(self, kb_name: str, document_key: str) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ExerciseHistory:
    """What this learner already met in one course path, split the way selection needs it.

    ``answer_shown`` and ``answers_seen_chapters`` are per user and span every path (an answer shown is never
    unseen). ``attempted`` (exercise id -> most recent attempt time) and ``skipped`` are per course path.
    Attempts count even when voided; skip rows (``attempt_index IS NULL``) are not attempts. Together they are
    the granular form of the union ``seen_exercise_ids`` returns.
    """

    answer_shown: frozenset[str] = frozenset()
    attempted: Mapping[str, float] = field(default_factory=dict)
    skipped: frozenset[str] = frozenset()
    answers_seen_chapters: frozenset[tuple[str, str]] = frozenset()

    @property
    def excluded_ids(self) -> frozenset[str]:
        """Ids not to pose as a new card: shown answers, attempts and skips."""
        return self.answer_shown | frozenset(self.attempted) | self.skipped

    @property
    def retryable_ids(self) -> frozenset[str]:
        """Attempted ids whose answer was never shown: the only ones a chapter fallback may re-pose."""
        return frozenset(self.attempted) - self.answer_shown

    def answers_seen_in_chapter(self, document_key: str, chapter_key: str) -> bool:
        """Did this learner see the answers of that whole chapter?"""
        return (
            bool(document_key and chapter_key)
            and (document_key, chapter_key) in self.answers_seen_chapters
        )


@runtime_checkable
class ExerciseHistoryReader(Protocol):
    """The learner's exercise history for the course being practised (read-only)."""

    def read(self) -> ExerciseHistory: ...


@dataclass(frozen=True, slots=True)
class ExerciseCandidate:
    """One exercise as it is posed: the cached stem with where it lives."""

    rank: int
    chunk_id: str
    text: str
    document_key: str
    page_index: int | None = None
    label: str = ""
    chapter: str = ""
    #: The registered source this exercise came from (``None`` outside the picker).
    source: ExerciseSource | None = field(default=None, compare=False)

    @property
    def exercise_id(self) -> str:
        """Stable identity of (document, first page, label, opening of the stem); retries share it."""
        payload = json.dumps(
            [self.document_key, self.page_index, self.label, self._stem_hash()],
            ensure_ascii=False,
            sort_keys=True,
        )
        return "bx-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]

    def _stem_hash(self) -> str:
        """A short hash of the stem's opening, ignoring whitespace and the printed number itself."""
        text = "".join(self.text.split())
        if self.label and text.startswith(self.label):
            text = text[len(self.label) :]
        text = text[: BookExerciseConfig.STEM_ID_CHARS]
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]

    @property
    def is_choice_or_blank(self) -> bool:
        """Choice or fill-in-the-blank: quick to answer, and not the preferred written-process practice."""
        return len(ChoiceOptions.extract(self.text)) >= 2 or bool(
            BookExerciseConfig.BLANK_MARK.search(self.text)
        )

    @classmethod
    def from_row(
        cls,
        rank: int,
        row: Mapping[str, Any],
        *,
        label: str = "",
        source: ExerciseSource | None = None,
    ) -> ExerciseCandidate | None:
        text = str(row.get("text") or "").strip()
        if not text:
            return None
        return cls(
            rank=rank,
            chunk_id=str(row.get("chunk_id") or ""),
            text=text,
            document_key=str(row.get("document_key") or ""),
            page_index=PageNumbers.index_of(row.get("page_index")),
            label=label,
            chapter=str(row.get("chapter") or ""),
            source=source,
        )


class PageNumbers:
    """0-based physical page indexes, as the index rows carry them."""

    @staticmethod
    def index_of(value: Any) -> int | None:
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    @staticmethod
    def number(value: int | None) -> int | None:
        """The 1-based page number a human reads."""
        return None if value is None else value + 1


class QuestionTypeScope:
    """The request's card type is a hard filter, not a label applied after the fact."""

    @classmethod
    def accepts(cls, candidate: ExerciseCandidate, question_type: str) -> bool:
        wanted = str(question_type or "").strip().casefold()
        if not wanted:
            return True
        is_choice = len(ChoiceOptions.extract(candidate.text)) >= 2
        if wanted == "choice":
            return is_choice
        if wanted == "short":
            return not is_choice
        return False


class ExamScope:
    """Exam-paper exercises are only eligible when the request explicitly allows them."""

    @classmethod
    def is_exam(cls, candidate: ExerciseCandidate) -> bool:
        located = " ".join([candidate.document_key, candidate.chapter]).strip()
        if located and cls._marked(located):
            return True
        opening = " ".join(candidate.text.split())[: BookExerciseConfig.EXAM_HEADING_CHARS]
        return cls._marked(opening)

    @classmethod
    def _marked(cls, text: str) -> bool:
        haystack = " ".join(str(text or "").split()).casefold()
        if not haystack:
            return False
        for marker in BookExerciseConfig.EXAM_MARKERS:
            needle = marker.casefold()
            if needle.isascii():
                if re.search(rf"(?<![a-z]){re.escape(needle)}(?![a-z])", haystack) is not None:
                    return True
            elif needle in haystack:
                return True
        return False


class AnswerText:
    """The answer content itself, without the book's own "答案" label."""

    #: A bare "答" only counts as a label when the book punctuates it ("答：…"); "答题要点" is content.
    LEADING_LABEL = re.compile(
        r"^\s*(?:(?:参考)?(?:答案|解答|解析)\s*[:：.．、]?|答\s*[:：.．、])\s*"
    )

    @classmethod
    def normalize(cls, text: str) -> str:
        return cls.LEADING_LABEL.sub("", str(text or "").strip(), count=1).strip()


class ChoiceOptions:
    """Options printed inside an exercise stem, when the stem is a multiple-choice question."""

    LINE = re.compile(r"^\s*[（(]?([A-Ea-e])[)）.．、:：]\s*(.+?)\s*$", re.MULTILINE)
    INLINE = re.compile(r"(?:^|(?<=\s))[（(]?([A-Ea-e])[)）.．、:：]\s*")

    @classmethod
    def extract(cls, stem: str) -> list[PendingOption]:
        return cls._from_lines(stem) or cls._from_inline(stem)

    @classmethod
    def _from_lines(cls, stem: str) -> list[PendingOption]:
        bodies = [
            (match.group(1).upper(), match.group(2).strip())
            for match in cls.LINE.finditer(stem)
            if match.group(2).strip()
        ]
        return cls._consecutive(bodies)

    @classmethod
    def _from_inline(cls, stem: str) -> list[PendingOption]:
        matches = list(cls.INLINE.finditer(stem))
        bodies = []
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(stem)
            body = stem[match.end() : end].strip(" \t\r\n;；")
            if body:
                bodies.append((match.group(1).upper(), body))
        return cls._consecutive(bodies)

    @staticmethod
    def _consecutive(bodies: list[tuple[str, str]]) -> list[PendingOption]:
        """Keep a well-formed run starting at A: labels A, B, C, … and at least two entries."""
        if len(bodies) < 2:
            return []
        expected = [chr(ord("A") + index) for index in range(len(bodies))]
        if [label for label, _body in bodies] != expected:
            return []
        return [PendingOption(label=label, body=body) for label, body in bodies]


class AnswerShape:
    """Is this answer a single number or expression (with an optional unit)?"""

    ALLOWED = re.compile(r"^[\s0-9A-Za-z.,+\-*/^=<>()[\]{}_|~%°√π×÷±−μΩ·′]+$")
    #: A trailing Chinese unit such as ``3.2 米每秒`` or ``15 牛顿``; never a leading or embedded phrase.
    CJK_UNIT = re.compile(r"\s*[一-鿿]{1,8}$")
    SENTENCE = re.compile(r"[，。；、：？！,;]")
    MAX_CHARS = 60
    MAX_TOKENS = 8

    @classmethod
    def is_numeric(cls, answer: str) -> bool:
        text = answer.strip()
        if not text or len(text) > cls.MAX_CHARS:
            return False
        if not any(character.isdigit() for character in text):
            return False
        if cls.SENTENCE.search(text) or len(text.split()) > cls.MAX_TOKENS:
            return False
        unit = cls.CJK_UNIT.search(text)
        if unit is not None:
            text = text[: unit.start()]
        return bool(text.strip()) and cls.ALLOWED.match(text) is not None


class GradingRoutes:
    """The deterministic route of one exercise: which grader decides the answer."""

    EXACT = "exact"
    NUMERIC = "numeric"
    ESSAY = "essay"
    PROOF = "proof"

    #: Routes whose grading is deterministic. Until the rubric-point grader lands, a proof or written answer has no
    #: verified rubric points, so its card gives feedback but never reaches Elo or mastery.
    COUNTING = frozenset({EXACT, NUMERIC})

    #: Sub-question markers: ``(1)``/``（2）``, ``(a)``, ``第2问``. A stem with them asks for several quantities.
    SUBQUESTION = re.compile(
        r"(?<![A-Za-z0-9_)\]])[（(]\s*(?:[1-9][0-9]?|[a-h]|i{1,3}|iv)\s*[)）]|第\s*[一二三四五六七八九十0-9]+\s*问"
    )

    @classmethod
    def asks_single_quantity(cls, stem: str) -> bool:
        return cls.SUBQUESTION.search(stem) is None

    @classmethod
    def of(cls, *, stem: str, answer: str, options: Sequence[PendingOption]) -> str:
        if len(options) >= 2:
            return cls.EXACT
        lowered = stem.casefold()
        if any(marker in lowered for marker in BookExerciseConfig.PROOF_MARKERS):
            return cls.PROOF
        if AnswerShape.is_numeric(answer) and cls.asks_single_quantity(stem):
            return cls.NUMERIC
        return cls.ESSAY

    @classmethod
    def question_type(cls, route: str) -> str:
        if route == cls.EXACT:
            return "choice"
        return "open" if route in {cls.ESSAY, cls.PROOF} else "short"


@dataclass(frozen=True, slots=True)
class PosedExercise:
    """The chosen exercise plus its cached answer (or none)."""

    candidate: ExerciseCandidate
    level: int
    answer: str = ""
    answer_ref: Mapping[str, Any] | None = None
    difficulty_source: str = "jev"


class BookExerciseUnavailable(RuntimeError):
    """No exercise could be posed this turn; ``reason`` says why."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class QuestionBankExerciseSources:
    """Production reader of the question bank's registered exercise sources (read-only)."""

    def __init__(self, path: Any | None = None) -> None:
        self._path = path

    def read(self, kb_names: Sequence[str]) -> Sequence[ExerciseSource]:
        from deeptutor.learning.qbank import store as qbank_store

        path = Path(self._path) if self._path is not None else Path(qbank_store.default_db_path())
        if not path.is_file():
            return []
        rows = qbank_store.QuestionBankStore.read_exercise_sources(path, list(kb_names))
        return [
            ExerciseSource(
                source_id=row["source_id"],
                kb_name=row["kb_name"],
                document_key=row["document_key"],
                solution_kb_name=row["solution_kb_name"],
                solution_document_key=row["solution_document_key"],
                answer_pages=tuple((int(a), int(b)) for a, b in row["answer_page_index_ranges"]),
                include_answers=bool(row["exercises_include_answers"]),
                chapter_spans=dict(row["chapter_spans"]),
                name=str(row.get("name") or ""),
                kind=str(row.get("kind") or "textbook"),
            )
            for row in rows
        ]


class QuestionBankExerciseIndex:
    """Production reader of the cached exercise index (read-only; a bank without it reads as empty)."""

    def __init__(self, path: Any | None = None) -> None:
        self._path = path

    def _bank(self) -> Path:
        from deeptutor.learning.qbank import store as qbank_store

        return Path(self._path) if self._path is not None else Path(qbank_store.default_db_path())

    def index(self, source_ids: Sequence[str]) -> Mapping[str, Mapping[str, Any]]:
        from deeptutor.learning.qbank.store import QuestionBankStore

        return QuestionBankStore.read_exercise_index(self._bank(), list(source_ids))

    def problems(self, source_id: str, chapter_key: str) -> Sequence[Mapping[str, Any]]:
        from deeptutor.learning.qbank.store import QuestionBankStore

        return QuestionBankStore.read_exercise_problems(self._bank(), source_id, chapter_key)


class LearningDataExerciseHistory:
    """Production reader of the learner's exercise history for one course path (read-only).

    It is the granular view over the same rows ``seen_exercise_ids`` unions: answer exposures (never voided),
    graded attempts and skipped cards. The SQL lives on :class:`LearningDataStore`; this class only supplies
    the learner store, user and path.
    """

    def __init__(
        self, learning_store: Any | None = None, *, path_id: str = "", user_id: str = ""
    ) -> None:
        self._learning = learning_store
        self._path_id = str(path_id or "")
        self._user_id = str(user_id or "")

    def read(self) -> ExerciseHistory:
        from deeptutor.learning.learning_data import LearningDataStore

        if self._learning is None:
            from deeptutor.learning.storage import LearningStore

            self._learning = LearningStore()
        return LearningDataStore.read_exercise_history(
            self._learning,
            user_id=self._user_id,
            path_id=self._path_id,
        )


@dataclass(frozen=True)
class ChapterOption:
    source: ExerciseSource
    chapter_key: str
    title: str
    status: str
    #: The index version the option was read from; ``chapter_key`` is a position, so a rebuild in between means
    #: the key may name another chapter.
    version: tuple[Any, Any] = (None, None)


class BookExercisePicker:
    """Pick one cached book exercise for a practice request and turn it into a ``PendingQuestion``.

    ``NOT_CONFIGURED`` reasons tell the student that no exercises are set up for this section (no source, no ready
    index, the chosen unit needs review or has none); the others are a transient "not this turn".

    The request is a contract, not a hint: ``question_type`` filters the problem shape, ``practice_only`` keeps the
    eventual answer out of mastery credit, and ``source_policy.allow_exam_questions`` controls whether exam papers
    may be used.
    """

    NO_SOURCES = "no_sources"
    INDEX_NOT_READY = "index_not_ready"
    CHAPTER_NOT_FOUND = "chapter_not_found"
    CHAPTER_NEEDS_REVIEW = "chapter_needs_review"
    CHAPTER_NO_EXERCISES = "chapter_no_exercises"
    #: Every eligible exercise of the chosen chapter is seen and none may be re-posed (the answer was shown).
    CHAPTER_EXHAUSTED = "chapter_exhausted"
    #: The learner's own history could not be read, so no possibly seen card may be posed.
    HISTORY_UNAVAILABLE = "history_unavailable"
    NOT_CONFIGURED = frozenset(
        {NO_SOURCES, INDEX_NOT_READY, CHAPTER_NOT_FOUND, CHAPTER_NEEDS_REVIEW, CHAPTER_NO_EXERCISES}
    )

    def __init__(
        self,
        *,
        jev: JevCaller,
        knowledge_bases: Sequence[str] = (),
        exercise_sources: ExerciseSourceReader | None = None,
        index: ExerciseIndexReader | None = None,
        fingerprints: BookFingerprints | None = None,
        exercise_history: ExerciseHistoryReader | None = None,
        on_stale: Callable[[str], Any] | None = None,
        target_level_for: Callable[[Any], int] | None = None,
        model: str | None = None,
        rng: random.Random | None = None,
        config: type[BookExerciseConfig] = BookExerciseConfig,
    ) -> None:
        self._jev = jev
        self._knowledge_bases = tuple(str(name) for name in knowledge_bases if str(name))
        self._exercise_sources = exercise_sources or QuestionBankExerciseSources()
        self._index = index or QuestionBankExerciseIndex()
        self._fingerprints = fingerprints
        self._exercise_history = exercise_history
        self._on_stale = on_stale
        self._target_level_for = target_level_for or self._default_target_level
        self._model = model or JevConfig.from_env().jev_model
        self._rng = rng or random.Random()
        self._config = config

    @property
    def config(self) -> type[BookExerciseConfig]:
        return self._config

    def _default_target_level(self, knowledge_point: Any) -> int:
        return self._config.DEFAULT_TARGET_LEVEL

    async def pose(
        self,
        *,
        request: Any,
        knowledge_point: Any,
        module_id: str = "",
        goal: str = "",
        chapter: str = "",
    ) -> PendingQuestion:
        """Choose the unit, pick a cached problem and build the card's question; never a card without a stem."""
        try:
            return await asyncio.wait_for(
                self._pose(
                    request=request,
                    knowledge_point=knowledge_point,
                    module_id=module_id,
                    goal=goal,
                    chapter=chapter,
                ),
                timeout=max(0.001, float(self._config.TIMEOUT_SECONDS)),
            )
        except TimeoutError:
            logger.warning(
                "book exercise picker timed out after %.1fs", self._config.TIMEOUT_SECONDS
            )
            raise BookExerciseUnavailable("timeout") from None

    async def _pose(
        self,
        *,
        request: Any,
        knowledge_point: Any,
        module_id: str,
        goal: str,
        chapter: str,
    ) -> PendingQuestion:
        name = str(getattr(knowledge_point, "name", "") or "")
        question_type = str(getattr(request, "question_type", "") or "").strip().casefold()
        if question_type == self._config.GROUP_QUESTION_TYPE:
            raise BookExerciseUnavailable("unsupported_question_type")
        if question_type and question_type not in self._config.SUPPORTED_QUESTION_TYPES:
            raise BookExerciseUnavailable("unsupported_question_type")
        allow_exam = self._allows_exam_questions(request)
        sources = self._usable_sources(request, allow_exam=allow_exam)
        options = await self._ready_options(sources)
        if not options:
            raise BookExerciseUnavailable(self.INDEX_NOT_READY)
        picked = await self._choose_chapter(options, name=name, goal=goal, chapter=chapter)
        if picked.status == "needs_review":
            raise BookExerciseUnavailable(self.CHAPTER_NEEDS_REVIEW)
        if picked.status != "ok":
            raise BookExerciseUnavailable(self.CHAPTER_NO_EXERCISES)
        history = await self._history()
        if history.answers_seen_in_chapter(picked.source.document_key, picked.chapter_key):
            raise BookExerciseUnavailable(self.CHAPTER_EXHAUSTED)
        rows = await asyncio.to_thread(
            self._index.problems, picked.source.source_id, picked.chapter_key
        )
        if not await self._same_version(picked):
            logger.info(
                "exercise index of %s changed during the pose; not posing this turn",
                picked.source.source_id,
            )
            raise BookExerciseUnavailable(self.INDEX_NOT_READY)
        problems = self._eligible(rows, picked, question_type=question_type, allow_exam=allow_exam)
        if not problems:
            raise BookExerciseUnavailable("no_exercise")
        fresh = [item for item in problems if item[0].exercise_id not in history.excluded_ids]
        chosen = None
        if fresh:
            chosen = self._nearest(
                fresh,
                self._target_level(knowledge_point),
                prefer_written=not question_type,
            )
        if chosen is None:
            chosen = self._least_recently_attempted(problems, history)
        if chosen is None:
            raise BookExerciseUnavailable(self.CHAPTER_EXHAUSTED)
        candidate, row = chosen
        answer = str(row.get("answer") or "")
        return self._pending(
            knowledge_point_id=str(getattr(knowledge_point, "id", "") or ""),
            module_id=module_id,
            posed=PosedExercise(
                candidate=candidate,
                level=self._row_level(row),
                answer=answer,
                answer_ref=self._answer_ref(picked.source, row) if answer else None,
                difficulty_source=str(row.get("difficulty_source") or "fallback"),
            ),
            chapter=picked.title,
            practice_only=bool(getattr(request, "practice_only", False)),
        )

    # --- sources and the index -------------------------------------------------------------------

    def _usable_sources(self, request: Any, *, allow_exam: bool) -> list[ExerciseSource]:
        """The course's registered sources, narrowed to the request's documents when any of them is registered."""
        try:
            sources = list(self._exercise_sources.read(self._knowledge_bases))
        except Exception as exc:  # noqa: BLE001 - fail closed, never pose from books nobody registered
            logger.warning("exercise sources unreadable (%s)", type(exc).__name__)
            raise BookExerciseUnavailable("sources_unavailable") from None
        if not allow_exam:
            sources = [source for source in sources if source.kind not in self._config.EXAM_KINDS]
        # A student reading a book asks for practice on it: when the request names documents that are registered
        # sources, pose from those books only. When it names none that is registered, every source is usable.
        wanted = set(self._document_keys(request))
        if wanted and any(source.document_key in wanted for source in sources):
            sources = [source for source in sources if source.document_key in wanted]
        if not sources:
            raise BookExerciseUnavailable(self.NO_SOURCES)
        return sources

    async def _ready_options(self, sources: Sequence[ExerciseSource]) -> list[ChapterOption]:
        """Every unit of every source whose cached index is ready and current; stale ones are rebuilt."""
        from deeptutor.learning.exercise_index import ExerciseIndexConfig, IndexTarget

        try:
            index = await asyncio.to_thread(
                self._index.index, [source.source_id for source in sources]
            )
        except Exception as exc:  # noqa: BLE001 - an unreadable index is "not configured", never a search
            logger.warning("exercise index unreadable (%s)", type(exc).__name__)
            return []
        options: list[ChapterOption] = []
        now = time.time()
        for source in sources:
            entry = index.get(source.source_id)
            if entry is None:
                self._stale(source.source_id, "missing")
                continue
            age = self._age(entry, now)
            if entry.get("status") == ExerciseIndexConfig.BUILDING:
                # A build that never finished (a crash, a killed worker) must not block the source forever.
                if age is not None and age > ExerciseIndexConfig.BUILD_STALE_SECONDS:
                    self._stale(source.source_id, "abandoned build")
                continue
            if entry.get("config_hash") != IndexTarget.of(source).config_hash:
                self._stale(source.source_id, "config")
                continue
            if entry.get("status") != ExerciseIndexConfig.READY:
                # A failed build with the same configuration is retried, but no more than once per retry period.
                if age is not None and age > ExerciseIndexConfig.FAILED_RETRY_SECONDS:
                    self._stale(source.source_id, "failed")
                continue
            if not await self._fingerprints_match(source, entry):
                self._stale(source.source_id, "ocr")
                continue
            for chapter in entry.get("chapters") or []:
                options.append(
                    ChapterOption(
                        source=source,
                        chapter_key=str(chapter.get("chapter_key")),
                        title=str(chapter.get("title") or ""),
                        status=str(chapter.get("status") or ""),
                        version=(entry.get("updated_at"), entry.get("rules_key")),
                    )
                )
        return options

    @staticmethod
    def _age(entry: Mapping[str, Any], now: float) -> float | None:
        stamp = entry.get("updated_at")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            return None
        return now - float(stamp)

    async def _same_version(self, picked: ChapterOption) -> bool:
        try:
            index = await asyncio.to_thread(self._index.index, [picked.source.source_id])
        except Exception:  # noqa: BLE001 - an unreadable index cannot vouch for the rows just read
            return False
        entry = index.get(picked.source.source_id) or {}
        return (entry.get("updated_at"), entry.get("rules_key")) == picked.version

    async def _fingerprints_match(self, source: ExerciseSource, entry: Mapping[str, Any]) -> bool:
        """A re-OCR'd book (or answer book) makes the cached problems stale; an unreadable library does not."""
        if self._fingerprints is None:
            return True
        checks = [(source.kb_name, source.document_key, entry.get("fingerprint"))]
        if source.has_solution_book:
            checks.append(
                (
                    source.solution_kb_name,
                    source.solution_document_key,
                    entry.get("answer_fingerprint"),
                )
            )
        for kb_name, document_key, cached in checks:
            try:
                current = await asyncio.to_thread(
                    self._fingerprints.fingerprint, kb_name, document_key
                )
            except Exception as exc:  # noqa: BLE001 - the cache was valid when built; keep using it
                logger.info("fingerprint check skipped (%s)", type(exc).__name__)
                continue
            if current is not None and current != cached:
                return False
        return True

    def _stale(self, source_id: str, why: str) -> None:
        logger.info("exercise index of %s is %s; scheduling a rebuild", source_id, why)
        if self._on_stale is None:
            return
        try:
            self._on_stale(source_id)
        except Exception:  # noqa: BLE001 - a rebuild that cannot be queued is retried on the next request
            logger.warning("exercise index rebuild could not be scheduled", exc_info=True)

    # --- the one JEV call --------------------------------------------------------------------------

    async def _choose_chapter(
        self, options: Sequence[ChapterOption], *, name: str, goal: str, chapter: str
    ) -> ChapterOption:
        offered = self._shortlist(options, chapter=chapter, name=name)
        several = len({option.source.source_id for option in offered}) > 1
        criteria: dict[str, str] = {}
        for index, option in enumerate(offered, 1):
            title = " ".join(option.title.split())[: self._config.OPTION_CHARS]
            label = (
                f"{option.source.name or option.source.document_key}：{title}" if several else title
            )
            criteria[f"c{index}"] = label
        prompts = LearningPrompts.section("book_exercise_chapter")
        criteria[self._config.NONE_OPTION] = prompts["none_option"]
        state = self._chapter_state(name=name, goal=goal, chapter=chapter)
        body = {
            "model": self._model,
            "state": state,
            "questions": {
                "chapter1": {
                    "type": "choice",
                    "instructions": self._chapter_question(),
                    "criteria": criteria,
                }
            },
        }
        try:
            response = await self._call_jev(body)
        except Exception as exc:  # noqa: BLE001 - no judge this turn is "not this turn", not "not configured"
            logger.warning("JEV chapter choice unavailable (%s)", type(exc).__name__)
            raise BookExerciseUnavailable("judge_unavailable") from None
        answers = response.get("answers") if isinstance(response, Mapping) else None
        answer = answers.get("chapter1") if isinstance(answers, Mapping) else None
        key = answer.get("choice") if isinstance(answer, Mapping) else None
        if key == self._config.NONE_OPTION:
            raise BookExerciseUnavailable(self.CHAPTER_NOT_FOUND)
        if not isinstance(key, str) or not re.fullmatch(r"c[0-9]+", key):
            raise BookExerciseUnavailable("judge_unavailable")
        position = int(key[1:]) - 1
        if not 0 <= position < len(offered):
            raise BookExerciseUnavailable("judge_unavailable")
        return offered[position]

    @staticmethod
    def _chapter_state(*, name: str, goal: str, chapter: str) -> str:
        prompts = LearningPrompts.section("book_exercise_chapter")
        return "\n".join(
            [
                LearningPrompts.render(prompts["knowledge_point"], name=name),
                LearningPrompts.render(prompts["course_goal"], goal=goal or name),
                LearningPrompts.render(
                    prompts["current_chapter"],
                    chapter=chapter or prompts["unknown_chapter"],
                ),
            ]
        )

    @staticmethod
    def _chapter_question() -> str:
        return LearningPrompts.text(("book_exercise_chapter", "question"))

    def _shortlist(
        self, options: Sequence[ChapterOption], *, chapter: str, name: str
    ) -> list[ChapterOption]:
        """At most ``MAX_CHAPTER_OPTIONS``. When there are more, the ones whose title shares the most with the
        learner's current chapter (then with the knowledge point) are kept, configured chapters before the rest;
        the kept options stay in book order, and the cut is logged with its count."""
        limit = int(self._config.MAX_CHAPTER_OPTIONS)
        if len(options) <= limit:
            return list(options)

        def grams(text: str) -> set[str]:
            flat = re.sub(r"\s+", "", str(text or "")).casefold()
            return {flat[i : i + 2] for i in range(len(flat) - 1)}

        near, topic = grams(chapter), grams(name)
        ranked = sorted(
            range(len(options)),
            key=lambda i: (
                -len(grams(options[i].title) & near),
                -len(grams(options[i].title) & topic),
                options[i].status != "ok",
                i,
            ),
        )
        kept = sorted(ranked[:limit])
        logger.warning(
            "chapter choice cut from %d to %d options (%d dropped)",
            len(options),
            limit,
            len(options) - limit,
        )
        return [options[i] for i in kept]

    # --- picking from the cached list -----------------------------------------------------------

    async def _history(self) -> ExerciseHistory:
        """The learner's seen items for this path; an unreadable history is a transient failure."""
        if self._exercise_history is None:
            return ExerciseHistory()
        try:
            return await asyncio.to_thread(self._exercise_history.read)
        except Exception as exc:  # noqa: BLE001 - never pose a possibly seen card on an unknown history
            logger.warning("exercise history unreadable (%s)", type(exc).__name__)
            raise BookExerciseUnavailable(self.HISTORY_UNAVAILABLE) from None

    def _eligible(
        self,
        rows: Sequence[Mapping[str, Any]],
        picked: ChapterOption,
        *,
        question_type: str,
        allow_exam: bool,
    ) -> list[tuple[ExerciseCandidate, Mapping[str, Any]]]:
        out: list[tuple[ExerciseCandidate, Mapping[str, Any]]] = []
        for row in rows:
            if not row.get("posable", True):
                continue
            chunk_ids = list(row.get("chunk_ids") or [])
            candidate = ExerciseCandidate(
                rank=int(row.get("ordinal") or len(out) + 1),
                chunk_id=str(chunk_ids[0]) if chunk_ids else "",
                text=str(row.get("stem") or "").strip(),
                document_key=picked.source.document_key,
                page_index=PageNumbers.index_of(row.get("page_start")),
                # The index stores the qualified label: unique across a chapter's restarted sections already.
                label=str(row.get("number") or ""),
                chapter=picked.title,
                source=picked.source,
            )
            if not candidate.text:
                continue
            if not allow_exam and ExamScope.is_exam(candidate):
                continue
            if not QuestionTypeScope.accepts(candidate, question_type):
                continue
            out.append((candidate, row))
        return out

    @staticmethod
    def _least_recently_attempted(
        problems: Sequence[tuple[ExerciseCandidate, Mapping[str, Any]]],
        history: ExerciseHistory,
    ) -> tuple[ExerciseCandidate, Mapping[str, Any]] | None:
        """The chapter fallback: the exercise practised longest ago whose answer was never shown."""
        retryable = [item for item in problems if item[0].exercise_id in history.retryable_ids]
        if not retryable:
            return None
        return min(
            retryable,
            key=lambda item: (history.attempted[item[0].exercise_id], item[0].rank),
        )

    def _nearest(
        self,
        problems: Sequence[tuple[ExerciseCandidate, Mapping[str, Any]]],
        target: int,
        *,
        prefer_written: bool,
    ) -> tuple[ExerciseCandidate, Mapping[str, Any]]:
        """The problems whose level is nearest *target* (written-process ones first); one of them at random."""

        def key(item: tuple[ExerciseCandidate, Mapping[str, Any]]) -> tuple[int, bool]:
            candidate, row = item
            return (
                abs(self._row_level(row) - target),
                prefer_written and candidate.is_choice_or_blank,
            )

        best = min(key(item) for item in problems)
        tied = [item for item in problems if key(item) == best]
        return tied[self._rng.randrange(len(tied))]

    def _row_level(self, row: Mapping[str, Any]) -> int:
        value = row.get("level")
        if isinstance(value, bool) or not isinstance(value, int):
            return self._config.FALLBACK_LEVEL
        return min(self._config.MAX_LEVEL, max(self._config.MIN_LEVEL, value))

    @staticmethod
    def _answer_ref(source: ExerciseSource, row: Mapping[str, Any]) -> dict[str, Any]:
        """Where the answer lives - a location, never content."""
        document = source.solution_document_key if source.has_solution_book else source.document_key
        return {
            "document_key": document,
            "page": PageNumbers.number(PageNumbers.index_of(row.get("answer_page"))),
        }

    def _document_keys(self, request: Any) -> list[str]:
        """``request.source_refs`` narrows the sources to the documents the turn came from."""
        keys: list[str] = []
        for ref in getattr(request, "source_refs", None) or []:
            key = str(getattr(ref, "document_key", "") or "")
            if key and key not in keys:
                keys.append(key)
        return keys

    @staticmethod
    def _allows_exam_questions(request: Any) -> bool:
        policy = getattr(request, "source_policy", None)
        if isinstance(policy, Mapping):
            return bool(policy.get("allow_exam_questions", False))
        return bool(getattr(policy, "allow_exam_questions", False))

    def _target_level(self, knowledge_point: Any) -> int:
        try:
            level = int(self._target_level_for(knowledge_point))
        except Exception:  # noqa: BLE001 - a broken target is not a broken practice turn
            return self._config.DEFAULT_TARGET_LEVEL
        return min(self._config.MAX_LEVEL, max(self._config.MIN_LEVEL, level))

    # --- the card ---------------------------------------------------------------------------------

    def _pending(
        self,
        *,
        knowledge_point_id: str,
        module_id: str,
        posed: PosedExercise,
        chapter: str,
        practice_only: bool = False,
    ) -> PendingQuestion:
        candidate = posed.candidate
        stem = candidate.text.strip()
        options = ChoiceOptions.extract(stem)
        route = GradingRoutes.of(stem=stem, answer=posed.answer, options=options)
        answer = posed.answer.strip()
        ungradable = False
        if route == GradingRoutes.EXACT:
            label = self._resolved_label(answer, options)
            if label:
                answer = label
            elif answer:
                # A prose key cannot be matched against a letter; keep the exercise but do not score it.
                ungradable = True
        profile: dict[str, Any] = {
            # ``status: ok`` keeps JEV fill-blank routing from replacing a classification made here.
            "version": 1,
            "status": "ok",
            "route": route,
        }
        if route in {GradingRoutes.EXACT, GradingRoutes.NUMERIC}:
            profile["deterministic"] = "allowed"
        if route in {GradingRoutes.ESSAY, GradingRoutes.PROOF}:
            profile["answer_surface"] = "markdown"
        ungradable_reason = ""
        if not answer:
            ungradable_reason = "no_verified_answer"
        elif ungradable:
            ungradable_reason = "unresolved_choice_key"
        if ungradable_reason:
            profile["gradable"] = False
            profile["ungraded_reason"] = (
                "This exercise has no verified answer key, so it is not scored."
            )
        provenance: dict[str, Any] = {
            "source_type": SOURCE_TYPE,
            "exercise_id": candidate.exercise_id,
            "difficulty_level": posed.level,
            "difficulty_source": posed.difficulty_source,
            "answer_ref": dict(posed.answer_ref or {}),
            "document_key": candidate.document_key,
            "chapter": str(chapter or ""),
        }
        if practice_only or ungradable_reason or route not in GradingRoutes.COUNTING:
            provenance["practice_only"] = True
        return PendingQuestion(
            question_id=f"bx-{uuid.uuid4().hex[:16]}",
            knowledge_point_id=knowledge_point_id,
            module_id=module_id,
            prompt=stem,
            question_type=GradingRoutes.question_type(route),
            expected_answer=answer,
            options=options if route == GradingRoutes.EXACT else [],
            difficulty=str(posed.level),
            provenance=provenance,
            grading_profile=profile,
        )

    @staticmethod
    def _resolved_label(answer: str, options: Sequence[PendingOption]) -> str:
        """A multiple-choice key is the option label; empty when the key names no option."""
        if not answer:
            return ""
        labels = {option.label.upper() for option in options}
        match = re.match(r"^\s*[（(]?\s*([A-Za-z])\s*[)）.．、:：]\s*(.*)$", answer, re.DOTALL)
        if match is not None and match.group(1).upper() in labels:
            return match.group(1).upper()
        if answer.strip().upper() in labels:
            return answer.strip().upper()
        return ""

    async def _call_jev(self, body: dict[str, Any]) -> Mapping[str, Any]:
        """One JEV request under the process-wide concurrency gate and the hard call timeout."""
        from deeptutor.learning import fill_blank_jev

        return await fill_blank_jev.call(self._jev, body)


__all__ = [
    "AnswerShape",
    "AnswerText",
    "BookExerciseConfig",
    "BookExercisePicker",
    "BookExerciseUnavailable",
    "BookFingerprints",
    "ChapterOption",
    "ChoiceOptions",
    "ExamScope",
    "ExerciseCandidate",
    "ExerciseHistory",
    "ExerciseHistoryReader",
    "ExerciseIndexReader",
    "ExerciseSource",
    "ExerciseSourceReader",
    "GradingRoutes",
    "JevCaller",
    "LearningDataExerciseHistory",
    "PageNumbers",
    "PosedExercise",
    "QuestionBankExerciseIndex",
    "QuestionBankExerciseSources",
    "QuestionTypeScope",
    "SOURCE_TYPE",
]
