# MIT-licensed project file (not derived from DeepTutor sources).
"""Chapter-located exercise extraction for registered question sources.

Book exercises sit in blocks at fixed places (usually the end of a chapter), and their wording rarely shares words
with the knowledge point they practise. So the exercises of a question source are not *searched* for per request;
they are extracted once per book, cached in the question bank, and a practice request only picks a chapter.

How a book marks its exercise blocks differs from book to book (「习题」, 「思考题」, a heading the book coins, "Problems", or no
heading at all), so the block heading is **learned per book**, not taken from a fixed list:

1. **Cheap candidates, no model** (:class:`CandidateFinder`): every chapter-tree title (compact), short headings
   that recur once per chapter near its end, a per-page density of numbered lines and question marks, and the common
   heading words as one more signal (never as a gate). Two chapters' best candidate pages are the samples.
2. **An LLM writes rules, code runs them** (:class:`RuleAuthor`): a bounded tool loop (``read_pages``,
   ``try_rules``, ``submit_rules``) in which the model returns a constrained JSON rule spec (:class:`RuleSpec`):
   the block mode and this book's block heading pattern(s), the problem and sub-question number patterns, and the
   answer patterns. The code only ever executes those regular expressions, under length and time limits
   (:class:`SafePattern`); no model output is executed as code.
3. **Self-check** (:class:`IndexAudit`): problems per chapter, zero problems where the signals show exercises,
   numbering continuity and the answer match rate. A failing chapter is ``needs_review`` and is never posed.
4. **Difficulty** (:class:`ChapterDifficulty`): one JEV request labels a whole chapter's list.
5. **Cache** (the question bank's exercise-index tables): rules per book OCR fingerprint; problems, answers and levels
   per (source x chapter). A re-OCR or a source configuration change makes the entry stale.

:class:`ExtractionPipeline` is steps 1-3 without any storage; :class:`ExerciseIndexBuilder` adds 4-5 for a source,
and :class:`ExtractionEvaluation` runs the pipeline over OCR markdown pages and returns a metadata-only report.
Pose (``BookExercisePicker``) reads only the cache plus one JEV ``choice`` call.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import socket
import time
from typing import Any, Protocol, runtime_checkable
import unicodedata
import uuid

from deeptutor.learning.prompts import LearningPrompts

logger = logging.getLogger(__name__)


class ExerciseIndexConfig:
    """Every limit of the extraction, in one place."""

    #: Rules schema version; bump it when the rule semantics change so cached rules are rewritten.
    RULES_VERSION = 4

    #: How a book's exercise block is delimited inside a chapter.
    BLOCK_HEADING = "heading"
    BLOCK_CHAPTER_END = "chapter_end"
    BLOCK_WHOLE_CHAPTER = "whole_chapter"
    BLOCK_MODES = (BLOCK_HEADING, BLOCK_CHAPTER_END, BLOCK_WHOLE_CHAPTER)

    #: Common heading words: one candidate signal among several, never the gate.
    KEYWORD_HEADING = re.compile(
        r"^\s*(?:#+\s*)?(?:本章|第\s*[0-9一二三四五六七八九十百]+\s*章\s*)?"
        r"(?:习\s*题|练\s*习|思\s*考\s*题|复\s*习\s*题|(?i:exercises?|problems?|questions?))(?![a-z])",
    )
    #: A heading line is short.
    HEADING_MAX_CHARS = 30
    #: A line that looks like a numbered item or a question, for the density signal.
    NUMBERED_LINE = re.compile(
        r"^\s*(?:[（(]?\s*[0-9]{1,3}\s*[)）.．、]|[0-9]{1,2}(?:\.[0-9]{1,3}){1,2}\s)"
    )
    QUESTION_MARK = re.compile(r"[?？]\s*$")
    #: A recurring heading counts when it appears in at least this share of chapters (and at least two) ...
    RECURRING_SHARE = 0.5
    #: ... inside the last part of the chapter (a share of its pages).
    RECURRING_TAIL = 0.5
    MAX_CANDIDATE_PAGES = 12
    MAX_RECURRING = 10
    MAX_TREE_TITLES = 400
    TREE_TITLE_CHARS = 40
    #: A page whose numbered-line density reaches this shows exercises for the self-check.
    DENSE_PAGE = 0.25
    DENSE_MIN_LINES = 4

    SAMPLE_CHAPTERS = 2
    SAMPLE_PAGES = 2
    MAX_TOOL_CALLS = 8
    #: The call by which the model must have run ``try_rules`` at least once.
    TRY_BY_CALL = 3
    #: An empty or unparseable reply is asked again this many times without spending a tool call.
    EMPTY_REPLY_RETRIES = 1
    #: Output budget of one rule-writing reply (thinking is switched off for the task kind).
    REPLY_MAX_TOKENS = 4000
    MAX_READ_PAGES = 4
    PAGE_CHARS = 4000
    REPORT_ISSUES = 8
    REPORT_CHAPTERS = 40
    #: The model's reply is parsed as JSON; a reply longer than this is not a rule spec.
    MAX_REPLY_CHARS = 20000

    #: Regex safety: every rule is one bounded pattern, matched from a line start, on a bounded line.
    MAX_PATTERN_CHARS = 200
    MAX_PATTERN_LIST = 8
    MAX_LINE_CHARS = 400
    MATCH_TIMEOUT_SECONDS = 0.05
    RUN_BUDGET_SECONDS = 10.0

    MAX_STEM_CHARS = 2000
    MAX_ANSWER_CHARS = 2000
    #: Below this share of problems with a matched answer, a chapter of a source that has answers needs review.
    MIN_ANSWER_MATCH = 0.8

    #: One JEV request per chapter labels at most this many problems (a longer list takes more requests).
    MAX_DIFFICULTY_PER_CALL = 60
    DIFFICULTY_STEM_CHARS = 240

    #: Index states of one source.
    READY = "ready"
    BUILDING = "building"
    FAILED = "failed"
    #: Chapter states.
    OK = "ok"
    NEEDS_REVIEW = "needs_review"
    NO_EXERCISES = "no_exercises"

    #: A worked solution's opener inside a stem: the stem would leak its own answer, so it is never posed.
    SOLUTION_LEAD = re.compile(r"(?:^|\s)(?:解答?|证明|答案?|(?i:solution|proof|answer))\s*[：:]")

    #: Background builds running at once in one process.
    MAX_CONCURRENT_BUILDS = 1
    #: A build still marked ``building`` after this long crashed or was killed: it is stale and may be redone.
    BUILD_STALE_SECONDS = 1800.0
    #: A failed build is retried no sooner than this after it failed (the same configuration would fail again).
    FAILED_RETRY_SECONDS = 3600.0


# --- the book as the extraction sees it ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BookSection:
    """One chapter-tree node: 0-based inclusive physical pages."""

    title: str
    start_page: int
    end_page: int
    level: int = 1
    #: The heading text printed where the unit starts, when it differs from ``title`` (a synthesised chapter).
    anchor: str = ""
    #: A unit the book does not print (front matter, the whole book): never counted when answers match by position.
    synthetic: bool = False


@dataclass(frozen=True, slots=True)
class BookLine:
    """One OCR line with where it came from."""

    page_index: int
    chunk_id: str
    text: str


@dataclass(frozen=True, slots=True)
class BookText:
    """One document's OCR text by page, its chapter tree and its OCR fingerprint."""

    document_key: str
    fingerprint: str
    sections: tuple[BookSection, ...] = ()
    pages: Mapping[int, tuple[BookLine, ...]] = field(default_factory=dict)

    @property
    def page_indexes(self) -> list[int]:
        return sorted(self.pages)

    def lines(
        self, start: int, end: int, *, skip: Sequence[tuple[int, int]] = ()
    ) -> list[BookLine]:
        out: list[BookLine] = []
        for index in self.page_indexes:
            if index < start or index > end:
                continue
            if any(a <= index <= b for a, b in skip):
                continue
            out.extend(self.pages[index])
        return out


class MarkdownBook:
    """A :class:`BookText` from OCR markdown pages (the offline evaluation's input).

    Pages come from a mapping ``{0-based page index: markdown}``, a directory of one file per page (the page index is
    the last number in the file name, else the sorted position), or one markdown file whose pages are separated by
    form feeds or ``<!-- page N -->`` markers. Without an explicit tree, markdown headings (``#`` to ``###``) are it.
    """

    PAGE_MARKER = re.compile(r"^\s*<!--\s*page\s*(\d+)\s*-->\s*$", re.IGNORECASE | re.MULTILINE)
    HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")

    @classmethod
    def load(
        cls,
        pages: Mapping[int, str] | str | Path | Callable[[], Mapping[int, str]],
        *,
        document_key: str = "book",
        sections: Sequence[BookSection] | None = None,
    ) -> BookText:
        texts = cls._texts(pages)
        book_pages = {
            index: tuple(
                BookLine(page_index=index, chunk_id=f"p{index}", text=line.strip())
                for line in str(text or "").splitlines()
                if line.strip()
            )
            for index, text in texts.items()
        }
        tree = tuple(sections) if sections is not None else cls._tree(texts)
        digest = hashlib.sha256(
            json.dumps(sorted(texts.items()), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return BookText(
            document_key=document_key,
            fingerprint=f"md:{digest[:20]}",
            sections=tree,
            pages=book_pages,
        )

    @classmethod
    def _texts(cls, pages: Any) -> dict[int, str]:
        if callable(pages):
            pages = pages()
        if isinstance(pages, Mapping):
            return {int(key): str(value or "") for key, value in pages.items()}
        path = Path(pages)
        if path.is_dir():
            files = sorted(
                p for p in path.iterdir() if p.is_file() and p.suffix.lower() in {".md", ".txt"}
            )
            out: dict[int, str] = {}
            for position, file in enumerate(files):
                numbers = re.findall(r"[0-9]+", file.stem)
                out[int(numbers[-1]) if numbers else position] = file.read_text(
                    encoding="utf-8", errors="replace"
                )
            return out
        text = path.read_text(encoding="utf-8", errors="replace")
        markers = list(cls.PAGE_MARKER.finditer(text))
        if markers:
            out = {}
            for index, marker in enumerate(markers):
                end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
                out[int(marker.group(1))] = text[marker.end() : end]
            return out
        return dict(enumerate(text.split("\f")))

    @classmethod
    def _tree(cls, texts: Mapping[int, str]) -> tuple[BookSection, ...]:
        heads: list[tuple[int, int, str]] = []
        for index in sorted(texts):
            for line in str(texts[index]).splitlines():
                match = cls.HEADING.match(line.strip())
                if match is not None:
                    heads.append((index, len(match.group(1)), match.group(2)))
        last = max(texts) if texts else 0
        out: list[BookSection] = []
        for position, (page, level, title) in enumerate(heads):
            end = last
            for later_page, later_level, _title in heads[position + 1 :]:
                if later_level <= level:
                    end = max(page, later_page - 1)
                    break
            out.append(BookSection(title=title, start_page=page, end_page=end, level=level))
        return tuple(out)


class PageTextAssembler:
    """Rebuild one page's lines from its index chunks.

    A page is stored as fixed-size character windows that overlap their neighbour; the overlap is found (not assumed)
    so a chunk that does not continue its predecessor is simply appended on a new line. Each line belongs to the
    chunk its first character came from.
    """

    MAX_OVERLAP = 400

    @classmethod
    def lines(cls, page_index: int, chunks: Sequence[tuple[str, str]]) -> tuple[BookLine, ...]:
        text = ""
        owners: list[tuple[int, int, str]] = []
        for chunk_id, content in chunks:
            content = str(content or "")
            if not content:
                continue
            cut = cls._overlap(text, content)
            if text and cut == 0 and not text.endswith("\n"):
                text += "\n"
            start = len(text) - cut
            text += content[cut:]
            owners.append((start, len(text), str(chunk_id)))
        out: list[BookLine] = []
        position = 0
        for raw in text.split("\n"):
            # The first chunk that holds the line's first character owns the line.
            owner = next(
                (chunk_id for start, end, chunk_id in owners if start <= position < end), ""
            )
            line = raw.strip()
            if line:
                out.append(BookLine(page_index=page_index, chunk_id=owner, text=line))
            position += len(raw) + 1
        return tuple(out)

    @classmethod
    def _overlap(cls, text: str, content: str) -> int:
        """Length of the longest suffix of *text* that *content* starts with (at least 8 characters)."""
        limit = min(len(text), len(content), cls.MAX_OVERLAP)
        for size in range(limit, 7, -1):
            if text.endswith(content[:size]):
                return size
        return 0


class ChapterNumber:
    """The chapter number printed in a title: 「第3章」, 「第三章」, "Chapter 3", "3 Forces"."""

    _DIGITS = {
        "零": 0,
        "〇": 0,
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    _PATTERNS = (
        re.compile(r"第\s*([0-9]+|[零〇一二两三四五六七八九十百]+)\s*[章篇讲单课]"),
        re.compile(r"(?i)\b(?:chapter|unit|lesson|part)\s+([0-9]+)"),
        # "3 Forces" or "3. Forces" is chapter 3; "3.2 Newton's laws" is a section, not a chapter.
        re.compile(r"^\s*([0-9]{1,3})(?:\s|[.．、:](?![0-9])|$)"),
    )

    @classmethod
    def of(cls, title: str) -> int | None:
        text = unicodedata.normalize("NFKC", str(title or "")).lstrip("# ")
        for pattern in cls._PATTERNS:
            match = pattern.search(text)
            if match is None:
                continue
            value = cls.number(match.group(1))
            if value is not None:
                return value
        return None

    #: A chapter proper: 「第3章」, 「第三讲」, "Chapter 3".
    _CHAPTER = re.compile(
        r"第\s*([0-9]+|[零〇一二两三四五六七八九十百]+)\s*[章讲单课]|(?i:\bchapter\s+([0-9]+)\b)"
    )
    #: A part of a book, above chapters: 「第一篇」, 「第二部分」, "Part II".
    _PART = re.compile(
        r"第\s*[0-9零〇一二两三四五六七八九十百]+\s*(?:篇|部分)|(?i:\bpart\s+[0-9ivx]+\b)"
    )
    #: A numbered section 「第N节」: below a chapter, but a usable unit when the chapter headings were lost.
    _SECTION = re.compile(r"第\s*([0-9零〇一二两三四五六七八九十百]+)\s*节")
    #: A leading designator such as "3", "2A" or "§4" (not "3.2", which is a section).
    _LEADING = re.compile(r"^\s*(?:§\s*)?([0-9]{1,3}[A-Za-z]?)(?=\s|[.．、:：]\s|$|[^\w.．])")

    @classmethod
    def label(cls, title: str) -> str | None:
        """The unit's designator as answers name it: "3" for 「第三章」 or "Chapter 3", "2A" for a "2A ..." section."""
        text = unicodedata.normalize("NFKC", str(title or "")).lstrip("# ")
        match = cls._CHAPTER.search(text)
        if match is not None:
            value = cls.number(match.group(1) or match.group(2))
            if value is not None:
                return str(value)
        match = cls._LEADING.match(text)
        if match is not None:
            return cls.key(match.group(1))
        value = cls.of(text)
        return None if value is None else str(value)

    @classmethod
    def key(cls, value: Any) -> str:
        """A captured chapter designator normalised for matching: numerals to digits, letters upper-case."""
        text = unicodedata.normalize("NFKC", str(value or "")).strip()
        number = cls.number(text)
        if number is not None:
            return str(number)
        return re.sub(r"[^0-9A-Za-z]", "", text).upper()

    @classmethod
    def strength(cls, title: str) -> float:
        """How much a title reads like a chapter: 1 for 「第N章」/"Chapter N", 0.5 for a leading number, 0.15 for a part."""
        text = unicodedata.normalize("NFKC", str(title or "")).lstrip("# ")
        if cls._PART.search(text):
            return 0.15
        if cls._CHAPTER.search(text):
            return 1.0
        if cls._LEADING.match(text):
            return 0.5
        if cls._SECTION.search(text):
            return 0.4
        return 0.0

    @classmethod
    def is_section(cls, title: str) -> bool:
        return bool(cls._SECTION.search(unicodedata.normalize("NFKC", str(title or ""))))

    @classmethod
    def section_number(cls, title: str) -> int | None:
        match = cls._SECTION.search(unicodedata.normalize("NFKC", str(title or "")))
        return None if match is None else cls.number(match.group(1))

    @classmethod
    def number(cls, value: Any) -> int | None:
        text = unicodedata.normalize("NFKC", str(value or "")).strip()
        if not text:
            return None
        if text.isdigit():
            return int(text)
        if not all(ch in cls._DIGITS or ch in "十百" for ch in text):
            return None
        total, current = 0, 0
        for ch in text:
            if ch == "百":
                total += (current or 1) * 100
                current = 0
            elif ch == "十":
                total += (current or 1) * 10
                current = 0
            else:
                current = cls._DIGITS[ch]
        return total + current


class ProblemNumber:
    """A printed problem number as a cache key and as an integer for the continuity check."""

    @staticmethod
    def key(value: Any) -> str:
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).strip(".．、:：")

    @staticmethod
    def last_int(key: str) -> int | None:
        found = re.findall(r"[0-9]+", key)
        return int(found[-1]) if found else None

    @staticmethod
    def parts(key: str) -> tuple[str, int] | None:
        """``("2-", 3)`` for "2-3": everything before the last number, and the last number. ``None`` without one."""
        match = re.search(r"([0-9]+)(?!.*[0-9])", key)
        if match is None:
            return None
        return key[: match.start()] + key[match.end() :], int(match.group(1))


# --- chapters and block candidates ----------------------------------------------------------------


class LineShape:
    """What an OCR line looks like, independent of any book's wording."""

    #: Titles shorter than this (flattened) are too short to recognise a line by.
    MIN_TITLE_CHARS = 4
    _MARKDOWN_HEADING = re.compile(r"^\s*#{1,6}\s")

    @staticmethod
    def flat(text: str) -> str:
        return re.sub(r"[\s#*_]+", "", unicodedata.normalize("NFKC", str(text or ""))).casefold()

    @classmethod
    def is_markdown_heading(cls, text: str) -> bool:
        return bool(cls._MARKDOWN_HEADING.match(str(text or "")))

    @classmethod
    def unmarked(cls, text: str) -> str:
        """The line without its markdown heading marks ("## 9-9 …" -> "9-9 …")."""
        return cls._MARKDOWN_HEADING.sub("", str(text or ""), count=1).strip()

    @classmethod
    def is_heading(cls, text: str, node_titles: Sequence[str] = ()) -> bool:
        if cls.is_markdown_heading(text):
            return True
        flat = cls.flat(text)
        return bool(flat) and flat in set(node_titles)


@dataclass(frozen=True, slots=True)
class IndexChapter:
    """One unit a student's request can be mapped to (a chapter, or a section when the tree is flat)."""

    key: str
    title: str
    ordinal: int
    start_page: int
    end_page: int
    number: int | None = None
    #: The designator answers use for this unit ("3", "2A"); ``None`` when the title has none.
    label: str | None = None
    #: The chapter's pages minus registered answer pages: where its exercise block is looked for.
    spans: tuple[tuple[int, int], ...] = ()
    #: Lines of ``start_page`` before the unit's own heading belong to the previous unit.
    start_line: int = 0
    #: Lines at the top of the page after ``end_page``, before the next unit's heading, still belong to this unit.
    spill_lines: int = 0
    #: Front matter or the whole book: a unit the book does not print as a chapter.
    synthetic: bool = False
    #: Pages where a chapter-tree node starts inside the unit (a problem group restarting there is a new group).
    node_pages: tuple[int, ...] = ()
    #: Titles of the chapter-tree nodes inside the unit, flattened (:meth:`LineShape.flat`): a line that is one of
    #: them is a heading, and a problem's statement never runs across it.
    node_titles: tuple[str, ...] = ()

    def lines(self, book: BookText) -> list[BookLine]:
        """The unit's lines at line, not page, granularity: a block that ends on the page where the next unit
        begins stays with the unit it started in."""
        out: list[BookLine] = []
        for start, end in self.spans:
            for index in book.page_indexes:
                if index < start or index > end:
                    continue
                page = book.pages[index]
                out.extend(page[self.start_line :] if index == self.start_page else page)
        if self.spill_lines:
            out.extend((book.pages.get(self.end_page + 1) or ())[: self.spill_lines])
        return out


class ChapterLayout:
    """The units of a question book from its chapter tree (no model, no heading words)."""

    def chapters(
        self, book: BookText, *, skip: Sequence[tuple[int, int]] = ()
    ) -> list[IndexChapter]:
        pages = book.page_indexes
        if not pages:
            return []
        units = self._units(book.sections, pages[0], pages[-1])
        anchors = [self._anchor_line(book, unit) for unit in units]
        chapters: list[IndexChapter] = []
        for index, unit in enumerate(units):
            follower = units[index + 1] if index + 1 < len(units) else None
            spill = 0
            if (
                follower is not None
                and follower.start_page == unit.end_page + 1
                and not any(a <= follower.start_page <= b for a, b in skip)
            ):
                spill = anchors[index + 1]
            chapters.append(
                IndexChapter(
                    key=str(index + 1),
                    title=unit.title,
                    ordinal=index + 1,
                    start_page=unit.start_page,
                    end_page=unit.end_page,
                    number=ChapterNumber.of(unit.title),
                    label=ChapterNumber.label(unit.title),
                    spans=self._spans(unit.start_page, unit.end_page, skip),
                    start_line=anchors[index],
                    spill_lines=spill,
                    synthetic=unit.synthetic,
                    node_pages=tuple(
                        sorted(
                            {
                                section.start_page
                                for section in book.sections
                                if unit.start_page <= section.start_page <= unit.end_page
                                # The unit's own heading node confirms nothing about the groups inside it.
                                and section.title not in {unit.title, unit.anchor}
                            }
                        )
                    ),
                    node_titles=tuple(
                        sorted(
                            {
                                LineShape.flat(section.title)
                                for section in book.sections
                                if unit.start_page <= section.start_page <= unit.end_page
                                and len(LineShape.flat(section.title)) >= LineShape.MIN_TITLE_CHARS
                            }
                        )
                    ),
                )
            )
        return chapters

    @staticmethod
    def _anchor_line(book: BookText, unit: BookSection) -> int:
        """Where the unit's heading sits on its first page (0 when it is not found there)."""

        flat = LineShape.flat
        wanted = flat(unit.anchor or unit.title)[:16]
        if len(wanted) < 2:
            return 0
        for index, line in enumerate(book.pages.get(unit.start_page) or ()):
            if flat(line.text).startswith(wanted):
                return index
        return 0

    @classmethod
    def _units(cls, sections: Sequence[BookSection], first: int, last: int) -> list[BookSection]:
        """The node set that looks most like the book's chapters, partitioning the book; the whole book without one.

        Candidates are every tree level, plus runs of chapter-numbered titles (「第N章」, "Chapter N", "3 ...")
        taken across levels, for trees whose levels are unreliable. Each candidate is scored on its count (a few to a
        few dozen units), its typical span (several pages, not one), how much of the book it covers and how much its
        titles read as consecutive chapter numbers; a part level (「篇」) and an over-fine level (hundreds of nodes) both
        lose to the chapter level. A unit runs to the next one's start, so section-level exercise blocks stay inside it.
        """
        usable = cls._without_contents_pages(
            [section for section in sections if section.end_page >= section.start_page]
        )
        total = max(1, last - first + 1)
        candidates: list[list[BookSection]] = [
            sorted((s for s in usable if s.level == level), key=lambda s: s.start_page)
            for level in sorted({section.level for section in usable})
        ]
        candidates.extend(cls._numbered_runs(usable))
        sections_only = sorted(
            (s for s in usable if ChapterNumber.is_section(s.title)),
            key=lambda s: (s.start_page, s.level),
        )
        if len(sections_only) >= cls.RUN_MIN_LENGTH:
            candidates.append(sections_only)
            # 「第一节」 restarts in every chapter: where it restarts, a chapter whose own heading was lost begins.
            restarts = [s for s in sections_only if ChapterNumber.section_number(s.title) == 1]
            if len(restarts) >= cls.RUN_MIN_LENGTH:
                candidates.append(
                    [
                        BookSection(
                            f"第{index}章", s.start_page, s.end_page, s.level, anchor=s.title
                        )
                        for index, s in enumerate(restarts, 1)
                    ]
                )
        best: list[BookSection] | None = None
        best_score = 0.0
        for nodes in candidates:
            nodes = cls._distinct_starts(nodes)
            if len(nodes) < 2:
                continue
            units = cls._partition(nodes)
            score = cls.score(units, total)
            if score > best_score:
                best, best_score = units, score
        if best is None:
            return [BookSection("全书", first, last, 1, synthetic=True)]
        if best[0].start_page > first:
            # Front matter (and a first chapter whose heading OCR lost) is a unit of its own.
            best = [
                BookSection("前言", first, best[0].start_page - 1, best[0].level, synthetic=True),
                *best,
            ]
        return best

    #: A page holding this many numbered titles is a table of contents, not where those chapters start.
    CONTENTS_TITLES_PER_PAGE = 4

    @classmethod
    def _without_contents_pages(cls, sections: Sequence[BookSection]) -> list[BookSection]:
        per_page: Counter[int] = Counter(
            s.start_page
            for s in sections
            if ChapterNumber.strength(s.title) > 0 or ChapterNumber.is_section(s.title)
        )
        crowded = {
            page for page, count in per_page.items() if count >= cls.CONTENTS_TITLES_PER_PAGE
        }
        return [
            s
            for s in sections
            if s.start_page not in crowded
            or not (ChapterNumber.strength(s.title) > 0 or ChapterNumber.is_section(s.title))
        ]

    @staticmethod
    def _distinct_starts(nodes: Sequence[BookSection]) -> list[BookSection]:
        out: list[BookSection] = []
        for node in sorted(nodes, key=lambda s: (s.start_page, s.level)):
            if out and node.start_page == out[-1].start_page:
                continue
            out.append(node)
        return out

    @staticmethod
    def _partition(nodes: Sequence[BookSection]) -> list[BookSection]:
        bounded: list[BookSection] = []
        for index, node in enumerate(nodes):
            end = nodes[index + 1].start_page - 1 if index + 1 < len(nodes) else node.end_page
            bounded.append(
                BookSection(
                    node.title, node.start_page, max(node.start_page, end), node.level, node.anchor
                )
            )
        return bounded

    #: Pages a chapter run must advance between two chapters (a table of contents lists them on one page).
    RUN_MIN_GAP = 2
    RUN_MIN_LENGTH = 3
    #: A section designator that names its chapter: "2.3 ...", "2A ...", "§2.3".
    SECTION_PREFIX = re.compile(r"^\s*(?:§\s*)?([0-9]{1,3})(?:[.．][0-9]{1,3}|[A-Z])(?![0-9])")

    @classmethod
    def _numbered_runs(cls, sections: Sequence[BookSection]) -> list[list[BookSection]]:
        """Chapter candidates that do not trust the tree's levels.

        * runs of chapter-numbered titles (「第N章」, "Chapter N", "3 ...") whose numbers go up by one and whose
          pages advance, started from every occurrence (a table of contents makes its own, very short run);
        * chapters implied by section designators ("2.1", "2.2" or "2A", "2B" -> chapter 2), for an OCR heading
          tree that lost the chapter headings themselves.
        """
        numbered = sorted(
            (
                s
                for s in sections
                if ChapterNumber.strength(s.title) >= 0.5 and ChapterNumber.of(s.title) is not None
            ),
            key=lambda s: (s.start_page, s.level),
        )
        runs: list[list[BookSection]] = []
        for index, first in enumerate(numbered):
            run = [first]
            for section in numbered[index + 1 :]:
                if ChapterNumber.of(section.title) == (
                    ChapterNumber.of(run[-1].title) or 0
                ) + 1 and (section.start_page - run[-1].start_page >= cls.RUN_MIN_GAP):
                    run.append(section)
            if len(run) >= cls.RUN_MIN_LENGTH:
                runs.append(run)
        implied: list[BookSection] = []
        for section in sorted(sections, key=lambda s: (s.start_page, s.level)):
            text = unicodedata.normalize("NFKC", section.title).lstrip("# ")
            match = cls.SECTION_PREFIX.match(text)
            if match is None:
                continue
            number = int(match.group(1))
            if implied and ChapterNumber.of(implied[-1].title) == number:
                continue
            if implied and number != (ChapterNumber.of(implied[-1].title) or 0) + 1:
                continue
            implied.append(
                BookSection(
                    f"第{number}章",
                    section.start_page,
                    section.end_page,
                    section.level,
                    anchor=section.title,
                )
            )
        if len(implied) >= cls.RUN_MIN_LENGTH:
            runs.append(implied)
        return runs

    @staticmethod
    def score(units: Sequence[BookSection], total_pages: int) -> float:
        count = len(units)
        if count < 2:
            return 0.0
        if count <= 2:
            count_f = 0.4
        elif count <= 4:
            count_f = 0.8
        elif count <= 60:
            count_f = 1.0
        elif count <= 120:
            count_f = 0.5
        else:
            count_f = 0.1
        spans = sorted(unit.end_page - unit.start_page + 1 for unit in units)
        median = spans[len(spans) // 2]
        wanted = 4 if total_pages >= 40 else 1
        span_f = min(1.0, median / wanted)
        coverage = (units[-1].end_page - units[0].start_page + 1) / max(1, total_pages)
        numbering = sum(ChapterNumber.strength(unit.title) for unit in units) / count
        numbers = [ChapterNumber.of(unit.title) for unit in units]
        longest = run = 1
        for previous, current in zip(numbers, numbers[1:]):
            run = run + 1 if previous is not None and current == previous + 1 else 1
            longest = max(longest, run)
        consecutive = longest / count if any(number is not None for number in numbers) else 0.0
        return (
            count_f
            * span_f
            * (0.3 + 0.7 * max(numbering, 0.8 * consecutive))
            * (0.4 + 0.6 * min(1.0, coverage))
        )

    @staticmethod
    def _spans(
        start: int, end: int, skip: Sequence[tuple[int, int]]
    ) -> tuple[tuple[int, int], ...]:
        """Registered answer pages are never exercise pages."""
        spans: list[tuple[int, int]] = []
        run: list[int] = []
        for page in range(start, end + 1):
            if any(a <= page <= b for a, b in skip):
                continue
            if run and page != run[-1] + 1:
                spans.append((run[0], run[-1]))
                run = []
            run.append(page)
        if run:
            spans.append((run[0], run[-1]))
        return tuple(spans)


@dataclass(frozen=True)
class CandidatePage:
    page_index: int
    chapter_key: str
    density: float
    numbered: int
    #: The candidate signals on the page: ``recurring``, ``keyword``, ``tree``, ``dense``.
    signals: tuple[str, ...] = ()

    @property
    def score(self) -> float:
        return self.density + 0.5 * len([signal for signal in self.signals if signal != "dense"])


@dataclass(frozen=True)
class BlockCandidates:
    """Cheap evidence of where a book's exercise blocks are; the model decides from it."""

    tree_titles: tuple[str, ...]
    recurring: tuple[str, ...]
    pages: tuple[CandidatePage, ...]

    @property
    def by_chapter(self) -> dict[str, list[CandidatePage]]:
        out: dict[str, list[CandidatePage]] = {}
        for page in self.pages:
            out.setdefault(page.chapter_key, []).append(page)
        return out

    def compact(self) -> dict[str, Any]:
        """What the model sees up front (page numbers are 1-based)."""
        return {
            "recurring_headings": list(self.recurring),
            "candidate_pages": [
                {
                    "page": page.page_index + 1,
                    "chapter": page.chapter_key,
                    "numbered_lines": page.numbered,
                    "density": round(page.density, 2),
                    "signals": list(page.signals),
                }
                for page in self.pages
            ],
        }


class CandidateFinder:
    """Find :class:`BlockCandidates` without a model."""

    def __init__(self, config: type[ExerciseIndexConfig] = ExerciseIndexConfig) -> None:
        self._config = config

    def find(self, book: BookText, chapters: Sequence[IndexChapter]) -> BlockCandidates:
        config = self._config
        titles = tuple(
            f"{'  ' * max(0, section.level - 1)}{section.title[: config.TREE_TITLE_CHARS]} (p{section.start_page + 1})"
            for section in list(book.sections)[: config.MAX_TREE_TITLES]
        )
        recurring = self._recurring(book, chapters)
        tree_starts = {
            section.start_page
            for section in book.sections
            if self.is_keyword(section.title) or self.shape(section.title) in recurring
        }
        scored: list[CandidatePage] = []
        for chapter in chapters:
            for start, end in chapter.spans:
                for index in range(start, end + 1):
                    lines = book.pages.get(index) or ()
                    if not lines:
                        continue
                    numbered = sum(
                        1
                        for line in lines
                        if config.NUMBERED_LINE.match(line.text)
                        or config.QUESTION_MARK.search(line.text)
                    )
                    density = numbered / len(lines)
                    signals: list[str] = []
                    if any(
                        self.shape(line.text) in recurring
                        for line in lines
                        if self.short(line.text)
                    ):
                        signals.append("recurring")
                    if any(self.is_keyword(line.text) for line in lines):
                        signals.append("keyword")
                    if index in tree_starts:
                        signals.append("tree")
                    if numbered >= config.DENSE_MIN_LINES and density >= config.DENSE_PAGE:
                        signals.append("dense")
                    if signals:
                        scored.append(
                            CandidatePage(index, chapter.key, density, numbered, tuple(signals))
                        )
        scored.sort(key=lambda page: (-page.score, page.page_index))
        return BlockCandidates(
            tree_titles=titles,
            recurring=tuple(sorted(recurring))[: config.MAX_RECURRING],
            pages=tuple(
                sorted(scored[: config.MAX_CANDIDATE_PAGES], key=lambda page: page.page_index)
            ),
        )

    def is_keyword(self, text: str) -> bool:
        return self.short(text) and bool(self._config.KEYWORD_HEADING.match(" ".join(text.split())))

    def dense_pages(self, book: BookText, chapter: IndexChapter) -> list[int]:
        config = self._config
        out: list[int] = []
        for start, end in chapter.spans:
            for index in range(start, end + 1):
                lines = book.pages.get(index) or ()
                numbered = sum(1 for line in lines if config.NUMBERED_LINE.match(line.text))
                if (
                    lines
                    and numbered >= config.DENSE_MIN_LINES
                    and numbered / len(lines) >= config.DENSE_PAGE
                ):
                    out.append(index)
        return out

    def short(self, text: str) -> bool:
        return 0 < len(" ".join(str(text or "").split())) <= self._config.HEADING_MAX_CHARS

    @staticmethod
    def shape(text: str) -> str:
        """A heading with its numbers and markup removed: 「习题 3.2」 and 「习题 4.1」 recur as 「习题」."""
        value = unicodedata.normalize("NFKC", str(text or "")).casefold()
        value = re.sub(r"[#*_`>|]+", " ", value)
        value = re.sub(r"[0-9一二三四五六七八九十百]+", " ", value)
        value = re.sub(r"[\s.．、:：()（）\-–—第章节]+", " ", value)
        return value.strip()

    def _recurring(self, book: BookText, chapters: Sequence[IndexChapter]) -> set[str]:
        """Short lines that appear near the end of a chapter, in at least half of the chapters."""
        if len(chapters) < 2:
            return set()
        seen: Counter[str] = Counter()
        for chapter in chapters:
            length = chapter.end_page - chapter.start_page + 1
            tail = chapter.start_page + int(length * (1 - self._config.RECURRING_TAIL))
            shapes = {
                self.shape(line.text)
                for line in book.lines(tail, chapter.end_page)
                if self.short(line.text) and not self._config.NUMBERED_LINE.match(line.text)
            }
            seen.update(shape for shape in shapes if len(shape) >= 2)
        needed = max(2, int(len(chapters) * self._config.RECURRING_SHARE + 0.999))
        return {shape for shape, count in seen.items() if count >= needed}


@dataclass(frozen=True, slots=True)
class AnswerRegion:
    """Where the answers of a source are: the solution book, or answer pages of the question book."""

    book: BookText | None
    #: Inclusive page spans of ``book`` that hold answers; empty means the whole book.
    spans: tuple[tuple[int, int], ...] = ()

    @property
    def present(self) -> bool:
        return self.book is not None

    def lines(self) -> list[BookLine]:
        if self.book is None:
            return []
        pages = self.book.page_indexes
        if not pages:
            return []
        spans = self.spans or ((pages[0], pages[-1]),)
        out: list[BookLine] = []
        for start, end in spans:
            out.extend(self.book.lines(start, end))
        return out


# --- rules --------------------------------------------------------------------------------------


class RuleSpecError(ValueError):
    """A rule spec the code refuses to run; the message goes back to the model."""


class RuleExecutionError(RuntimeError):
    """A rule that blew a safety limit while running (a timeout or the run budget)."""


class SafePattern:
    """One model-written regular expression, refused or bounded before it ever runs.

    * at most ``MAX_PATTERN_CHARS`` characters and no backreferences;
    * matched with ``match`` from a line start on a line cut to ``MAX_LINE_CHARS``;
    * each match carries ``MATCH_TIMEOUT_SECONDS`` when the ``regex`` engine is available (it is a dependency of
      ``tiktoken``); without it, nested unbounded repeats (``(a+)+``) are refused instead. The whole run has a time
      budget either way.
    """

    __slots__ = ("source", "_compiled", "_timeout", "groups")

    def __init__(self, source: str, compiled: Any, timeout: float | None, groups: int) -> None:
        self.source = source
        self._compiled = compiled
        self._timeout = timeout
        self.groups = groups

    @classmethod
    def compile(
        cls,
        source: Any,
        *,
        name: str,
        groups: int = 0,
        config: type[ExerciseIndexConfig] = ExerciseIndexConfig,
        engine: Any = "auto",
    ) -> SafePattern:
        if not isinstance(source, str) or not source.strip():
            raise RuleSpecError(f"{name}: must be a non-empty string")
        if len(source) > config.MAX_PATTERN_CHARS:
            raise RuleSpecError(f"{name}: longer than {config.MAX_PATTERN_CHARS} characters")
        if re.search(r"\\[1-9]|\(\?P=|\\g<|\\k<", source):
            raise RuleSpecError(f"{name}: backreferences are not allowed")
        try:
            plain = re.compile(source)
        except re.error as exc:
            raise RuleSpecError(f"{name}: invalid regular expression ({exc})") from None
        if plain.groups < groups:
            raise RuleSpecError(f"{name}: needs {groups} capturing group(s)")
        module = cls.engine() if engine == "auto" else engine
        if module is None:
            # Without a per-match timeout, refuse the shapes that backtrack catastrophically.
            if cls.nested_repeat(source):
                raise RuleSpecError(
                    f"{name}: nested repeats or alternatives under a repeat, such as (a+)+ or (a|aa)+, are not allowed"
                )
            return cls(source, plain, None, plain.groups)
        try:
            compiled = module.compile(source, flags=module.VERSION0)
        except Exception:  # noqa: BLE001 - never run it unbounded instead
            raise RuleSpecError(f"{name}: not supported by the bounded regex engine") from None
        return cls(source, compiled, float(config.MATCH_TIMEOUT_SECONDS), plain.groups)

    @staticmethod
    def engine() -> Any:
        try:
            import regex  # type: ignore[import-untyped]
        except ImportError:
            return None
        return regex

    @classmethod
    def nested_repeat(cls, source: str) -> bool:
        try:
            import re._parser as parser  # type: ignore[import-not-found]
        except ImportError:  # pragma: no cover - older interpreters
            try:
                import sre_parse as parser  # type: ignore[no-redef]
            except ImportError:
                return True
        try:
            tree = parser.parse(source)
        except Exception:  # noqa: BLE001 - an unknown shape is refused
            return True
        return cls._walk(tree, parser, inside=False)

    @classmethod
    def _walk(cls, items: Any, parser: Any, *, inside: bool) -> bool:
        repeats = {
            getattr(parser, name)
            for name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT")
            if hasattr(parser, name)
        }
        for op, value in items:
            if op in repeats:
                _low, high, sub = value
                unbounded = high > 1
                if unbounded and inside:
                    return True
                if cls._walk(sub, parser, inside=inside or unbounded):
                    return True
            elif op is getattr(parser, "SUBPATTERN", None):
                if cls._walk(value[-1], parser, inside=inside):
                    return True
            elif op is getattr(parser, "BRANCH", None):
                # Alternatives under a repeat can overlap ("(a|aa)+") and backtrack exponentially.
                if inside:
                    return True
                if any(cls._walk(branch, parser, inside=inside) for branch in value[1]):
                    return True
            elif op in {getattr(parser, "ASSERT", None), getattr(parser, "ASSERT_NOT", None)}:
                if cls._walk(value[1], parser, inside=inside):
                    return True
            elif op is getattr(parser, "ATOMIC_GROUP", None):
                if cls._walk(value, parser, inside=inside):
                    return True
        return False

    def match(self, line: str) -> Any:
        text = line[: ExerciseIndexConfig.MAX_LINE_CHARS]
        if self._timeout is None:
            return self._compiled.match(text)
        try:
            return self._compiled.match(text, timeout=self._timeout)
        except TimeoutError:
            # The pattern itself stays out of the message: it can quote the book, and the message reaches logs.
            raise RuleExecutionError("a pattern ran past its time limit") from None

    #: A compound number joined by a dash: "2-3", "2–3".
    _DASH_TAIL = re.compile(r"[-–—][0-9]{1,3}")
    _DASH_HEAD = re.compile(r"[0-9]{1,3}[-–—]$")

    def number(self, match: Any) -> str:
        """The captured number (group 1), or the whole match without a group.

        A dash-joined compound ("2-3") is kept whole even when the pattern captured only one side of it: the chapter
        part alone would make every problem of the chapter the same number.
        """
        if self.groups < 1 or match.group(1) is None:
            return ProblemNumber.key(match.group(0))
        value = match.group(1)
        text = match.string
        start, end = match.start(1), match.end(1)
        if value.isdigit():
            tail = self._DASH_TAIL.match(text, end)
            if tail is not None:
                value += tail.group(0)
            else:
                head = self._DASH_HEAD.search(text[max(0, start - 4) : start])
                if head is not None:
                    value = head.group(0) + value
        return ProblemNumber.key(value)


@dataclass(frozen=True)
class RuleSpec:
    """The constrained rule spec a model may write: one mode word and regular expressions. No code."""

    block_mode: str
    problem_number: SafePattern
    block_start: tuple[SafePattern, ...] = ()
    block_end: tuple[SafePattern, ...] = ()
    skip_headings: tuple[SafePattern, ...] = ()
    resume_headings: tuple[SafePattern, ...] = ()
    sub_question: SafePattern | None = None
    answer_chapter_heading: SafePattern | None = None
    answer_number: SafePattern | None = None

    FIELDS = (
        "block_mode",
        "block_start",
        "block_end",
        "skip_headings",
        "resume_headings",
        "problem_number",
        "sub_question",
        "answer_chapter_heading",
        "answer_number",
    )

    @classmethod
    def parse(
        cls,
        payload: Any,
        *,
        needs_answers: bool,
        config: type[ExerciseIndexConfig] = ExerciseIndexConfig,
    ) -> RuleSpec:
        if not isinstance(payload, Mapping):
            raise RuleSpecError("rules must be a JSON object")
        unknown = sorted(str(key) for key in payload if key not in cls.FIELDS)
        if unknown:
            raise RuleSpecError(f"unknown field(s): {', '.join(unknown)}")
        mode = str(payload.get("block_mode") or config.BLOCK_HEADING)
        if mode not in config.BLOCK_MODES:
            raise RuleSpecError(f"block_mode must be one of {', '.join(config.BLOCK_MODES)}")

        def one(name: str, *, groups: int = 0, required: bool = False) -> SafePattern | None:
            value = payload.get(name)
            if value in (None, ""):
                if required:
                    raise RuleSpecError(f"{name}: required")
                return None
            return SafePattern.compile(value, name=name, groups=groups, config=config)

        def many(name: str) -> tuple[SafePattern, ...]:
            value = payload.get(name)
            if value in (None, "", []):
                return ()
            if isinstance(value, str):
                value = [value]
            if not isinstance(value, list) or len(value) > config.MAX_PATTERN_LIST:
                raise RuleSpecError(f"{name}: a list of at most {config.MAX_PATTERN_LIST} patterns")
            return tuple(
                SafePattern.compile(item, name=f"{name}[{index}]", config=config)
                for index, item in enumerate(value)
            )

        starts = many("block_start")
        if mode == config.BLOCK_HEADING and not starts:
            raise RuleSpecError("block_start: required when block_mode is heading")
        number = one("problem_number", groups=1, required=True)
        assert number is not None
        return cls(
            block_mode=mode,
            problem_number=number,
            block_start=starts,
            block_end=many("block_end"),
            skip_headings=many("skip_headings"),
            resume_headings=many("resume_headings"),
            sub_question=one("sub_question"),
            answer_chapter_heading=one("answer_chapter_heading", groups=1),
            answer_number=one("answer_number", groups=1, required=needs_answers),
        )

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"block_mode": self.block_mode}
        for name in self.FIELDS[1:]:
            value = getattr(self, name)
            if isinstance(value, SafePattern):
                out[name] = value.source
            elif isinstance(value, tuple) and value:
                out[name] = [item.source for item in value]
        return out

    def starts_block(self, text: str) -> bool:
        return any(pattern.match(text) for pattern in self.block_start)


# --- running the rules --------------------------------------------------------------------------


@dataclass
class ExtractedProblem:
    number: str
    ordinal: int
    block: int
    page_start: int
    page_end: int
    chunk_ids: list[str]
    lines: list[str]
    sub_questions: int = 0
    answer: str = ""
    answer_page: int | None = None
    level: int | None = None
    difficulty_source: str = ""
    needs_review: bool = False

    @property
    def stem(self) -> str:
        return "\n".join(self.lines).strip()

    #: The printed number in front of a statement: "3.", "2-3", "(4)", "习题 5".
    _NUMBER_PREFIX = re.compile(r"^\s*(?:[（(]?[0-9A-Za-z][0-9A-Za-z\-–—.．]*[)）.．、:：]?)?\s*")
    #: A proof task opens its own statement: 「证明：对任意…」 asks for a proof, it does not give one.
    _PROOF_PROMPT = re.compile(r"^(?:证明|求证|试证|(?i:prove|show that))\s*[：:]?")

    @property
    def contains_answer(self) -> bool:
        """Does the stem carry its own solution? A 「证明：」 that opens the statement is the task, not a solution;
        any solution opener after the statement has begun is one."""
        text = self.stem
        first = self.lines[0] if self.lines else ""
        body = first[self._NUMBER_PREFIX.match(first).end() :] if first else ""
        prompt = self._PROOF_PROMPT.match(body)
        if prompt is not None:
            offset = len(first) - len(body) + prompt.end()
            text = text[:0] + " " + text[offset:]
        return bool(ExerciseIndexConfig.SOLUTION_LEAD.search(text))

    @property
    def too_long(self) -> bool:
        return len(self.stem) > ExerciseIndexConfig.MAX_STEM_CHARS

    @property
    def crosses_heading(self) -> bool:
        """A heading-looking line inside the statement: the span ran past where the problem ended."""
        return any(LineShape.is_markdown_heading(line) for line in self.lines[1:])

    @property
    def posable(self) -> bool:
        return (
            not self.needs_review
            and bool(self.stem)
            and not self.contains_answer
            and not self.too_long
            and not self.crosses_heading
        )


@dataclass
class ChapterRun:
    chapter: IndexChapter
    problems: list[ExtractedProblem] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    status: str = ExerciseIndexConfig.OK
    #: The signals say this chapter has an exercise block (a heading the rules recognise, or a dense page).
    expects_exercises: bool = False
    #: The printed label of each problem block ("2A", "1.3") when its heading carries one.
    block_labels: dict[int, str] = field(default_factory=dict)
    #: Problem numbers where a group restarted at 1 with no heading or tree node to confirm it.
    unconfirmed_restarts: list[str] = field(default_factory=list)
    #: Why the answer groups could not be aligned with the problem blocks (empty when they were, or none exist).
    alignment_issue: str = ""
    #: The answer groups aligned one-for-one with the problem blocks.
    alignment_confirmed: bool = False

    @property
    def usable(self) -> int:
        """The problems the chapter may pose: the population the index stores and the answer rate counts."""
        return sum(1 for problem in self.problems if not problem.needs_review)

    @property
    def answered(self) -> int:
        return sum(1 for problem in self.problems if problem.answer and not problem.needs_review)

    @property
    def answer_rate(self) -> float:
        """Matched answers over usable problems: a flagged problem neither counts nor props the rate up."""
        return self.answered / self.usable if self.usable else 0.0

    def qualified_number(self, problem: ExtractedProblem) -> str:
        """The problem's index label, section-qualified only where numbering restarts would collide.

        A single block keeps the printed number even when its heading prints a section label: the label adds no
        distinction there, and changing it would change every exercise id of an already-seen chapter. A block label
        that two blocks share is no distinction either, so those blocks are told apart by their ordinal instead.
        """
        blocks = sorted({item.block for item in self.problems})
        if len(blocks) < 2:
            return problem.number
        label = self.block_labels.get(problem.block, "")
        printed = [self.block_labels.get(block, "") for block in blocks]
        if label and printed.count(label) == 1:
            if problem.number.startswith(label) and (
                len(problem.number) == len(label) or problem.number[len(label)] in ".-:/"
            ):
                return problem.number
            return f"{label}:{problem.number}"
        return f"s{problem.block}:{problem.number}"


@dataclass(frozen=True)
class AnswerEntry:
    number: str
    page_index: int
    text: str


@dataclass
class AnswerGroup:
    """One run of answers that belongs to one problem block: under its own heading, or until the numbers restart."""

    label: str | None
    entries: list[AnswerEntry] = field(default_factory=list)


class SectionLabel:
    """A section designator printed in a heading line: "2A" / "1.A" in 「Exercises 1.A」, "1.3" in 「习题 1.3」."""

    _PATTERN = re.compile(
        r"(?<![0-9A-Za-z.．])([0-9]{1,3}(?:[.．][0-9]{1,3}|[.．]?[A-Z]))(?![0-9A-Za-z])"
    )

    @classmethod
    def of(cls, text: str) -> str | None:
        found = cls._PATTERN.findall(unicodedata.normalize("NFKC", str(text or "")))
        return cls.key(found[-1]) if found else None

    @staticmethod
    def key(value: Any) -> str:
        return (
            re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")))
            .replace("．", ".")
            .upper()
        )


class AnswerChapters:
    """Which unit an answer heading names: by designator ("3", "2A"), by chapter number, then by position.

    A section designator such as "2A" names chapter 2 when the units are chapters; inside the chapter its answers
    form their own group, aligned with the problem block of the same label (see ``RuleRunner._attach_answers``).
    """

    def __init__(self, chapters: Sequence[IndexChapter], *, headings: int | None = None) -> None:
        real = [chapter for chapter in chapters if not chapter.synthetic]
        self._by_label = {chapter.label: chapter.key for chapter in real if chapter.label}
        self._by_number = {
            chapter.number: chapter.key for chapter in real if chapter.number is not None
        }
        # By position only among printed chapters, and only when the answers name exactly as many chapters: a
        # synthetic front unit or a missing chapter would otherwise shift every answer by one.
        self._by_ordinal = (
            {position: chapter.key for position, chapter in enumerate(real, 1)}
            if headings is not None and headings == len(real)
            else {}
        )
        self._chapter_labels = {chapter.key: chapter.label for chapter in real}

    def own_label(self, key: str) -> str | None:
        return self._chapter_labels.get(key)

    def key_for(self, raw: Any) -> str | None:
        label = ChapterNumber.key(raw)
        if not label:
            return None
        if label in self._by_label:
            return self._by_label[label]
        # A section designator names its chapter: "2A", "1.A" and "2.3" are chapter 2 or 1.
        prefix = re.match(r"^([0-9]+)(?:[.][0-9]+|[.]?[A-Z]{1,2})$", SectionLabel.key(raw))
        number = int(prefix.group(1)) if prefix else (int(label) if label.isdigit() else None)
        if number is None:
            return None
        if self._by_number:
            return self._by_number.get(number)
        return self._by_ordinal.get(number)


class RuleRunner:
    """Execute a :class:`RuleSpec` over the chapters and the answer region. Regex only."""

    def __init__(self, config: type[ExerciseIndexConfig] = ExerciseIndexConfig) -> None:
        self._config = config

    def run(
        self,
        spec: RuleSpec,
        *,
        book: BookText,
        chapters: Sequence[IndexChapter],
        answers: AnswerRegion,
    ) -> list[ChapterRun]:
        deadline = time.monotonic() + float(self._config.RUN_BUDGET_SECONDS)
        finder = CandidateFinder(self._config)
        runs: list[ChapterRun] = []
        #: Lines cut into problems; when the answers are in the same book they are never read as answers.
        used: set[int] = set()
        for chapter in chapters:
            lines = chapter.lines(book)
            run = self._chapter(spec, chapter, lines, deadline, used)
            run.expects_exercises = self._expects(spec, book, chapter, lines, finder)
            runs.append(run)
        if answers.present and spec.answer_number is not None:
            exclude = used if answers.book is book else set()
            segments = self._answer_segments(spec, answers, chapters, deadline, exclude)
            for run in runs:
                self._attach_answers(run, segments.get(run.chapter.key, []))
        return runs

    def _expects(
        self,
        spec: RuleSpec,
        book: BookText,
        chapter: IndexChapter,
        lines: Sequence[BookLine],
        finder: CandidateFinder,
    ) -> bool:
        """Does the unit show an exercise block, so that zero problems is a failure rather than "none here"?

        Yes when the rules' own block heading appears in it, or when one of its pages is dense with lines the rules'
        problem pattern accepts. A page of numbered prose (an enumerated list in a chapter's text) that the problem
        pattern does not accept is no signal: such a unit with no problems has no exercises.
        """
        if spec.block_start and any(
            spec.starts_block(line.text) for line in lines if finder.short(line.text)
        ):
            return True
        for page in finder.dense_pages(book, chapter):
            hits = sum(
                1 for line in book.pages.get(page) or () if spec.problem_number.match(line.text)
            )
            if hits >= self._config.DENSE_MIN_LINES:
                return True
        return False

    @staticmethod
    def _tick(deadline: float) -> None:
        if time.monotonic() > deadline:
            raise RuleExecutionError("the rules ran past the time budget")

    def _chapter(
        self,
        spec: RuleSpec,
        chapter: IndexChapter,
        lines: Sequence[BookLine],
        deadline: float,
        used: set[int],
    ) -> ChapterRun:
        config = self._config
        if spec.block_mode == config.BLOCK_CHAPTER_END:
            lines = self._chapter_end(spec, lines, deadline)
        run = ChapterRun(chapter=chapter)
        block = 1
        active = spec.block_mode != config.BLOCK_HEADING
        skipping = False
        saw_section_heading = False
        pending_label: str | None = None
        current: ExtractedProblem | None = None

        def close() -> None:
            nonlocal current
            if current is not None and current.lines:
                run.problems.append(current)
            current = None

        for line in lines:
            self._tick(deadline)
            text = line.text
            if spec.block_mode == config.BLOCK_HEADING and spec.starts_block(text):
                close()
                if active:
                    block += 1
                active = True
                skipping = False
                saw_section_heading = False
                pending_label = None
                label = SectionLabel.of(text)
                if label:
                    run.block_labels[block] = label
                continue
            if active and spec.block_end and any(pattern.match(text) for pattern in spec.block_end):
                close()
                active = spec.block_mode == config.BLOCK_WHOLE_CHAPTER
                saw_section_heading = False
                pending_label = None
                continue
            if not active:
                continue
            if spec.skip_headings and any(pattern.match(text) for pattern in spec.skip_headings):
                close()
                skipping = True
                continue
            if spec.resume_headings and any(
                pattern.match(text) for pattern in spec.resume_headings
            ):
                close()
                skipping = False
                block += 1
                saw_section_heading = False
                pending_label = None
                label = SectionLabel.of(text)
                if label:
                    run.block_labels[block] = label
                continue
            match, text = self._number_match(spec, text)
            if match is None and LineShape.is_heading(text, chapter.node_titles):
                # A heading ends the statement: the problem never runs across it into what follows.
                close()
                label = SectionLabel.of(text)
                # Only a heading that prints a section designator marks a boundary where numbering may restart;
                # a heading inside a problem ("### Hint") followed by a numbered list is no new section.
                saw_section_heading = label is not None
                if label:
                    pending_label = label
                continue
            if match is not None:
                if skipping and not spec.resume_headings:
                    skipping = False
                if skipping:
                    continue
                close()
                number = spec.problem_number.number(match)
                parts = ProblemNumber.parts(number)
                in_block = [p for p in run.problems if p.block == block]
                if (
                    parts is not None
                    and parts[1] == 1
                    and in_block
                    and in_block[-1].number != number
                ):
                    # A group that restarts at 1 (one 习题 group per section) is a new block; the same number twice
                    # in a row is a duplicate, not a new group. With no heading in between it must be confirmed by a
                    # chapter-tree node on that page or by the answer alignment, or the chapter is checked by hand.
                    block += 1
                    if line.page_index not in chapter.node_pages and not saw_section_heading:
                        run.unconfirmed_restarts.append(number)
                if pending_label and block not in run.block_labels:
                    run.block_labels[block] = pending_label
                saw_section_heading = False
                pending_label = None
                current = ExtractedProblem(
                    number=number,
                    ordinal=len(run.problems) + 1,
                    block=block,
                    page_start=line.page_index,
                    page_end=line.page_index,
                    chunk_ids=[line.chunk_id] if line.chunk_id else [],
                    lines=[text],
                )
                used.add(id(line))
                continue
            if skipping or current is None:
                continue
            used.add(id(line))
            current.lines.append(text)
            current.page_end = line.page_index
            if line.chunk_id and line.chunk_id not in current.chunk_ids:
                current.chunk_ids.append(line.chunk_id)
            if spec.sub_question is not None and spec.sub_question.match(text):
                current.sub_questions += 1
        close()
        for index, problem in enumerate(run.problems, 1):
            problem.ordinal = index
        return run

    @staticmethod
    def _number_match(spec: RuleSpec, text: str) -> tuple[Any, str]:
        """The problem-number match of a line; a number rendered as a heading ("## 9-9 …") still counts, and the
        problem then starts with the line without its heading marks."""
        match = spec.problem_number.match(text)
        if match is None and LineShape.is_markdown_heading(text):
            unmarked = LineShape.unmarked(text)
            match = spec.problem_number.match(unmarked)
            # A section heading such as "## 1.2 …" or "## 1.A …" is not problem 1: the number must not run on
            # into more ASCII digits or letters without a separator space. ASCII only: ``str.isalnum`` is true
            # for CJK too, so "## 1.求证 …" would be dropped as a heading instead of read as problem 1.
            if match is not None and (
                unmarked[match.end() - 1 : match.end()].isspace()
                or not re.match(r"[0-9A-Za-z]", unmarked[match.end() : match.end() + 1])
            ):
                return match, unmarked
            match = None
        return match, text

    def _chapter_end(
        self, spec: RuleSpec, lines: Sequence[BookLine], deadline: float
    ) -> list[BookLine]:
        """A block without a heading: from the last problem numbered 1 to the end of the chapter."""
        start = None
        for index, line in enumerate(lines):
            self._tick(deadline)
            match, _text = self._number_match(spec, line.text)
            if match is not None and ProblemNumber.last_int(spec.problem_number.number(match)) == 1:
                start = index
        return [] if start is None else list(lines[start:])

    def _answer_segments(
        self,
        spec: RuleSpec,
        answers: AnswerRegion,
        chapters: Sequence[IndexChapter],
        deadline: float,
        exclude: set[int],
    ) -> dict[str, list[AnswerGroup]]:
        """``{unit key: answer groups in book order}``. A heading starts a group (labelled when it names a section);
        inside a group, numbering that restarts at 1 starts another one, exactly as on the problem side."""
        lines = [line for line in answers.lines() if id(line) not in exclude]
        parts: list[tuple[str | None, str | None, list[BookLine]]] = []
        if spec.answer_chapter_heading is not None:
            heading = spec.answer_chapter_heading
            raw_keys = [
                heading.number(m) for line in lines if (m := heading.match(line.text)) is not None
            ]
            locate = AnswerChapters(chapters, headings=self._distinct_chapters(raw_keys))
            current: tuple[str | None, str | None] = (None, None)
            bucket: list[BookLine] = []
            for line in lines:
                self._tick(deadline)
                match = heading.match(line.text)
                if match is not None:
                    parts.append((current[0], current[1], bucket))
                    raw = heading.number(match)
                    key = locate.key_for(raw)
                    label = SectionLabel.key(raw)
                    # A heading that names the chapter itself is no section label.
                    own = locate.own_label(key) if key is not None else None
                    current = (
                        key,
                        None if own is not None and ChapterNumber.key(raw) == own else label,
                    )
                    bucket = []
                    continue
                bucket.append(line)
            parts.append((current[0], current[1], bucket))
        elif answers.book is not None and answers.book.sections and not answers.spans:
            labelled = [
                (section, ChapterNumber.label(section.title)) for section in answers.book.sections
            ]
            locate = AnswerChapters(
                chapters, headings=self._distinct_chapters([lab for _s, lab in labelled if lab])
            )
            for section, label in labelled:
                key = locate.key_for(label) if label is not None else None
                if key is None:
                    continue
                section_lines = answers.book.lines(section.start_page, section.end_page)
                own = locate.own_label(key)
                parts.append(
                    (
                        key,
                        None if label == own else SectionLabel.key(label),
                        [line for line in section_lines if id(line) not in exclude],
                    )
                )
        elif len([chapter for chapter in chapters if not chapter.synthetic]) == 1:
            only = next(chapter for chapter in chapters if not chapter.synthetic)
            parts.append((only.key, None, lines))
        segments: dict[str, list[AnswerGroup]] = {}
        for key, label, bucket in parts:
            if key is None:
                continue
            segments.setdefault(key, []).extend(self._groups(spec, bucket, label, deadline))
        return segments

    @staticmethod
    def _distinct_chapters(raw_keys: Sequence[Any]) -> int:
        numbers: set[str] = set()
        for raw in raw_keys:
            section = re.match(r"^([0-9]+)(?:[.][0-9]+|[.]?[A-Z]{1,2})$", SectionLabel.key(raw))
            numbers.add(section.group(1) if section else ChapterNumber.key(raw))
        return len(numbers)

    def _groups(
        self, spec: RuleSpec, lines: Sequence[BookLine], label: str | None, deadline: float
    ) -> list[AnswerGroup]:
        groups: list[AnswerGroup] = []
        current = AnswerGroup(label=label)
        for entry in self._entries(spec, lines, deadline):
            parts = ProblemNumber.parts(entry.number)
            if (
                parts is not None
                and parts[1] == 1
                and current.entries
                and current.entries[-1].number != entry.number
            ):
                groups.append(current)
                current = AnswerGroup(label=None)
            current.entries.append(entry)
        groups.append(current)
        return [group for group in groups if group.entries]

    def _entries(
        self, spec: RuleSpec, lines: Sequence[BookLine], deadline: float
    ) -> list[AnswerEntry]:
        pattern = spec.answer_number
        if pattern is None:
            return []
        entries: list[AnswerEntry] = []
        number = ""
        page = 0
        text: list[str] = []
        for line in lines:
            self._tick(deadline)
            match = pattern.match(line.text)
            if match is not None:
                if number:
                    entries.append(AnswerEntry(number, page, "\n".join(text)))
                number = pattern.number(match)
                page = line.page_index
                text = [line.text[match.end() :].strip()]
                continue
            if number:
                text.append(line.text)
        if number:
            entries.append(AnswerEntry(number, page, "\n".join(text)))
        return entries

    def _attach_answers(self, run: ChapterRun, groups: Sequence[AnswerGroup]) -> None:
        """Pair answer groups with problem blocks, then answers with problems by number inside each pair.

        Pairing is by section label when both sides print one, else by position, and only when the counts agree.
        Every answer number of a group must name a problem of its block, and no number may repeat inside a group.
        Anything else (a lost block heading, a chapter-end block that kept one of two groups, numbered steps inside
        an answer) leaves the whole chapter unanswered with an alignment issue: a shifted key is worse than none.
        """
        from deeptutor.learning.book_exercise import AnswerText

        groups = [group for group in groups if group.entries]
        if not groups or not run.problems:
            return
        blocks: dict[int, list[ExtractedProblem]] = {}
        for problem in run.problems:
            blocks.setdefault(problem.block, []).append(problem)
        order = list(blocks)
        pairs: list[tuple[int, AnswerGroup]] = []
        labelled = all(group.label for group in groups) and all(
            run.block_labels.get(block) for block in order
        )
        if labelled:
            by_label = {run.block_labels[block]: block for block in order}
            if len(by_label) != len(order) or len({group.label for group in groups}) != len(groups):
                run.alignment_issue = "repeated_section_label"
                return
            for group in groups:
                block = by_label.get(str(group.label))
                if block is None:
                    run.alignment_issue = "answer_section_without_problems"
                    return
                pairs.append((block, group))
        else:
            if len(groups) != len(order):
                run.alignment_issue = "answer_groups_do_not_match_problem_blocks"
                return
            pairs = list(zip(order, groups, strict=True))
            for block, group in pairs:
                # Position is only a fallback for missing labels: a label both sides print must still agree.
                block_label = run.block_labels.get(block)
                if group.label and block_label and group.label != block_label:
                    run.alignment_issue = "section_label_mismatch"
                    return
        for block, group in pairs:
            keys = [entry.number for entry in group.entries]
            if len(set(keys)) != len(keys):
                run.alignment_issue = "repeated_answer_number"
                return
            if not set(keys) <= {problem.number for problem in blocks[block]}:
                run.alignment_issue = "answer_number_without_problem"
                return
        for block, group in pairs:
            by_number = {entry.number: entry for entry in group.entries}
            for problem in blocks[block]:
                entry = by_number.get(problem.number)
                if entry is None:
                    continue
                answer = AnswerText.normalize(entry.text)[: self._config.MAX_ANSWER_CHARS].strip()
                if answer:
                    problem.answer = answer
                    problem.answer_page = entry.page_index
        run.alignment_confirmed = True


class IndexAudit:
    """The code's own check of a rule run; a failing chapter is never posed."""

    def __init__(self, config: type[ExerciseIndexConfig] = ExerciseIndexConfig) -> None:
        self._config = config

    def check(self, runs: Sequence[ChapterRun], *, needs_answers: bool) -> None:
        for run in runs:
            run.issues = []
            if not run.problems:
                if run.expects_exercises:
                    run.status = self._config.NEEDS_REVIEW
                    run.issues.append(
                        {"issue": "zero_problems", "page": run.chapter.start_page + 1}
                    )
                else:
                    run.status = self._config.NO_EXERCISES
                continue
            self._numbering(run)
            chapter_failed = False
            crossing = [problem for problem in run.problems if problem.crosses_heading]
            if crossing:
                run.issues.append(self._issue("stem_boundary", crossing[0]))
                chapter_failed = True
            if run.unconfirmed_restarts and not run.alignment_confirmed:
                run.issues.append(
                    {"issue": "unconfirmed_restart", "number": run.unconfirmed_restarts[0]}
                )
                chapter_failed = True
            if needs_answers and run.alignment_issue:
                run.issues.append({"issue": "answer_alignment", "reason": run.alignment_issue})
                chapter_failed = True
            elif needs_answers and run.usable and run.answer_rate < self._config.MIN_ANSWER_MATCH:
                missing = [
                    problem
                    for problem in run.problems
                    if not problem.answer and not problem.needs_review
                ]
                run.issues.append(
                    {
                        "issue": "answer_mismatch",
                        "matched": run.answered,
                        "problems": run.usable,
                        "first_unmatched": missing[0].number if missing else "",
                        "page": missing[0].page_start + 1 if missing else None,
                    }
                )
                chapter_failed = True
            if not any(problem.posable for problem in run.problems):
                chapter_failed = True
            run.status = self._config.NEEDS_REVIEW if chapter_failed else self._config.OK

    def _numbering(self, run: ChapterRun) -> None:
        blocks: dict[int, list[ExtractedProblem]] = {}
        for problem in run.problems:
            blocks.setdefault(problem.block, []).append(problem)
        for problems in blocks.values():
            previous: tuple[str, int] | None = None
            seen: dict[tuple[str, int], ExtractedProblem] = {}
            for index, problem in enumerate(problems):
                parts = ProblemNumber.parts(problem.number)
                if parts is None:
                    continue
                prefix, value = parts
                before = problems[index - 1] if index else None
                if previous is None:
                    if value != 1:
                        self._flag(
                            run, problem, (before,), self._issue("does_not_start_at_one", problem)
                        )
                elif parts in seen:
                    self._flag(
                        run,
                        problem,
                        (seen[parts], before),
                        self._issue("duplicate_number", problem),
                    )
                elif prefix != previous[0] or value != previous[1] + 1:
                    expected = (
                        f"{previous[0]}{previous[1] + 1}" if previous[0] else str(previous[1] + 1)
                    )
                    self._flag(
                        run,
                        problem,
                        (before,),
                        {**self._issue("numbering_gap", problem), "expected": expected},
                    )
                seen.setdefault(parts, problem)
                previous = parts

    @staticmethod
    def _flag(
        run: ChapterRun,
        problem: ExtractedProblem,
        neighbours: tuple[ExtractedProblem | None, ...],
        issue: dict[str, Any],
    ) -> None:
        """Flag a problem whose number disagrees with its neighbours, and those neighbours too.

        A lost marker (the OCR dropped "2.") leaves the second problem's text inside the first one's statement, so
        the first problem poses two statements under one number; with no answer book nothing else would catch it. The
        same holds around a repeated marker. The problems around the disagreement stay out of the index, and the rest
        of the chapter does not.
        """
        problem.needs_review = True
        for neighbour in neighbours:
            if neighbour is not None and neighbour is not problem:
                neighbour.needs_review = True
        run.issues.append(issue)

    @staticmethod
    def _issue(code: str, problem: ExtractedProblem) -> dict[str, Any]:
        return {"issue": code, "number": problem.number, "page": problem.page_start + 1}


class ExerciseIndexReport:
    """Per-chapter numbers shared by the tool loop, the cache summary, the admin page and the evaluation.

    Metadata only: keys, numbers, counts, pages and issue codes. No line of book text.
    """

    @staticmethod
    def chapters(runs: Sequence[ChapterRun], *, limit: int, issues: int) -> dict[str, Any]:
        return {
            "chapters": [
                {
                    "key": run.chapter.key,
                    "pages": [run.chapter.start_page + 1, run.chapter.end_page + 1],
                    "status": run.status,
                    "problems": len(run.problems),
                    "numbers": [problem.number for problem in run.problems[:40]],
                    "problem_pages": sorted({problem.page_start + 1 for problem in run.problems})[
                        :20
                    ],
                    "answers_matched": run.answered,
                    "answer_rate": round(run.answer_rate, 3),
                    "issues": run.issues[:issues],
                }
                for run in runs[:limit]
            ],
            "summary": ExerciseIndexReport.summary(runs),
        }

    @staticmethod
    def summary(runs: Sequence[ChapterRun]) -> dict[str, Any]:
        config = ExerciseIndexConfig
        ok = [run for run in runs if run.status == config.OK]
        return {
            "chapters": len(ok),
            "problems": sum(
                sum(1 for problem in run.problems if not problem.needs_review) for run in ok
            ),
            "answers_matched": sum(run.answered for run in ok),
            "needs_review": [run.chapter.key for run in runs if run.status == config.NEEDS_REVIEW],
            "no_exercises": sum(1 for run in runs if run.status == config.NO_EXERCISES),
        }


# --- samples and the rule-writing loop -----------------------------------------------------------


@dataclass(frozen=True)
class RuleSample:
    chapters: tuple[IndexChapter, ...]
    question_pages: tuple[int, ...]
    answer_pages: tuple[int, ...]


class SampleLocator:
    """Two chapters' best candidate pages (one or two pages each) and the matching answer pages (no model)."""

    def __init__(self, config: type[ExerciseIndexConfig] = ExerciseIndexConfig) -> None:
        self._config = config

    def locate(
        self,
        chapters: Sequence[IndexChapter],
        candidates: BlockCandidates,
        answers: AnswerRegion,
        book: BookText,
    ) -> RuleSample:
        per_chapter = candidates.by_chapter
        ranked = sorted(
            (chapter for chapter in chapters if chapter.key in per_chapter),
            key=lambda chapter: (
                -max(page.score for page in per_chapter[chapter.key]),
                chapter.ordinal,
            ),
        )
        picks = sorted(ranked[: self._config.SAMPLE_CHAPTERS], key=lambda chapter: chapter.ordinal)
        pages: list[int] = []
        known = set(book.pages)
        for chapter in picks:
            best = max(per_chapter[chapter.key], key=lambda page: (page.score, -page.page_index))
            pages.extend(
                index
                for index in range(best.page_index, best.page_index + self._config.SAMPLE_PAGES)
                if index in known and index <= chapter.end_page
            )
        return RuleSample(
            chapters=tuple(picks),
            question_pages=tuple(dict.fromkeys(pages)),
            answer_pages=tuple(dict.fromkeys(self._answer_pages(picks, answers))),
        )

    def _answer_pages(self, picks: Sequence[IndexChapter], answers: AnswerRegion) -> list[int]:
        book = answers.book
        if book is None or not book.pages:
            return []
        lines = answers.lines()
        allowed = sorted({line.page_index for line in lines})
        if not allowed:
            return []
        out: list[int] = []
        for chapter in picks:
            start = None
            if chapter.number is not None and not answers.spans:
                for section in book.sections:
                    if (
                        ChapterNumber.of(section.title) == chapter.number
                        and section.start_page in allowed
                    ):
                        start = section.start_page
                        break
            if start is None and chapter.number is not None:
                heading = re.compile(
                    rf"^\s*(?:#+\s*)?(?:第\s*{chapter.number}\s*章|(?i:chapter)\s+{chapter.number}\b)"
                )
                start = next((line.page_index for line in lines if heading.match(line.text)), None)
            if start is None:
                start = allowed[0]
            out.extend([page for page in allowed if page >= start][: self._config.SAMPLE_PAGES])
        return out


@runtime_checkable
class RuleWriter(Protocol):
    """The model behind the tool loop: chat messages in, one JSON reply out."""

    async def reply(self, messages: list[dict[str, str]]) -> str: ...


@dataclass
class AuthoringResult:
    spec: RuleSpec | None
    calls: int = 0
    submitted: bool = False
    error: str = ""
    tools: list[str] = field(default_factory=list)
    #: Empty or truncated replies asked again (they do not count as calls).
    retries: int = 0


@dataclass
class BuildInputs:
    """Everything a rule run needs; the tool loop and the final run share it."""

    book: BookText
    chapters: list[IndexChapter]
    answers: AnswerRegion
    candidates: BlockCandidates
    needs_answers: bool


class RuleAuthor:
    """The bounded tool loop in which a model writes the rule spec and the code tries it.

    Tools (the model answers ``{"tool": name, "args": {...}}``):

    * ``read_pages`` ``{"book": "questions"|"answers", "pages": [PDF page numbers]}``;
    * ``try_rules`` ``{"rules": {...}, "scope": "sample"|"all"|<chapter key>}`` - per-chapter counts, gaps, answer
      match rate and the pages where things went wrong;
    * ``submit_rules`` ``{"rules": {...}}`` - the final spec.

    At most ``MAX_TOOL_CALLS`` replies. Without a submission the last spec that parsed is used; the audit still
    decides every chapter.
    """

    TOOLS = ("read_pages", "try_rules", "submit_rules")

    def __init__(
        self, writer: RuleWriter, config: type[ExerciseIndexConfig] = ExerciseIndexConfig
    ) -> None:
        self._writer = writer
        self._config = config

    async def author(self, inputs: BuildInputs, sample: RuleSample) -> AuthoringResult:
        messages = [
            {"role": "system", "content": self._system(inputs)},
            {"role": "user", "content": self._opening(inputs, sample)},
        ]
        result = AuthoringResult(spec=None)
        for _ in range(int(self._config.MAX_TOOL_CALLS)):
            result.calls += 1
            try:
                reply = await self._reply(messages, result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a failed model call ends the loop, not the build
                result.error = f"model_unavailable:{type(exc).__name__}"
                logger.warning("exercise rules: model call failed (%s)", type(exc).__name__)
                break
            messages.append({"role": "assistant", "content": reply})
            outcome, finished = await self._tool(reply, inputs, sample, result)
            if finished:
                result.submitted = True
                return result
            messages.append(
                {
                    "role": "user",
                    "content": json.dumps({"tool_result": outcome}, ensure_ascii=False),
                }
            )
        if result.spec is None and not result.error:
            result.error = "no_rules"
        return result

    async def _reply(self, messages: list[dict[str, str]], result: AuthoringResult) -> str:
        """One tool call's reply. An empty or truncated (unparseable) reply is asked again once, without spending a
        call of the budget: a reasoning model that ran out of tokens says nothing about the rules."""
        reply = ""
        for attempt in range(1 + int(self._config.EMPTY_REPLY_RETRIES)):
            reply = str(await self._writer.reply(list(messages)) or "")[
                : self._config.MAX_REPLY_CHARS
            ]
            if self._parses(reply):
                return reply
            if attempt < int(self._config.EMPTY_REPLY_RETRIES):
                result.retries += 1
        return reply

    @classmethod
    def _parses(cls, reply: str) -> bool:
        try:
            return isinstance(json.loads(cls._unfenced(reply)), Mapping)
        except ValueError:
            return False

    async def _tool(
        self, reply: str, inputs: BuildInputs, sample: RuleSample, result: AuthoringResult
    ) -> tuple[Any, bool]:
        try:
            payload = json.loads(self._unfenced(reply))
        except ValueError:
            payload = None
        if not isinstance(payload, Mapping):
            result.tools.append("invalid")
            return {"error": "reply was not one JSON object"}, False
        tool = str(payload.get("tool") or "")
        if isinstance(payload.get("args"), Mapping):
            args = payload["args"]
        else:
            # A model that puts the arguments beside "tool" means the same call.
            args = {key: value for key, value in payload.items() if key != "tool"}
        result.tools.append(tool if tool in self.TOOLS else "invalid")
        if tool == "read_pages":
            return self._read_pages(inputs, args), False
        if tool not in self.TOOLS:
            return {
                "error": f"unknown tool {tool[:40]!r}; use read_pages, try_rules or submit_rules"
            }, False
        try:
            spec = RuleSpec.parse(
                args.get("rules"), needs_answers=inputs.needs_answers, config=self._config
            )
        except RuleSpecError as exc:
            return {"error": str(exc)}, False
        result.spec = spec
        if tool == "submit_rules":
            return {}, True
        scope = str(args.get("scope") or "sample")
        return await asyncio.to_thread(self._try, spec, inputs, sample, scope), False

    @staticmethod
    def _unfenced(reply: str) -> str:
        text = reply.strip()
        fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
        return fenced.group(1) if fenced else text

    def _read_pages(self, inputs: BuildInputs, args: Mapping[str, Any]) -> Any:
        which = str(args.get("book") or "questions")
        book = inputs.book if which != "answers" else inputs.answers.book
        if book is None:
            return {"error": "this source has no answer material"}
        pages = args.get("pages")
        if not isinstance(pages, list):
            return {"error": "pages must be a list of PDF page numbers"}
        wanted = [
            int(page) - 1
            for page in pages[: self._config.MAX_READ_PAGES]
            if isinstance(page, int) and not isinstance(page, bool)
        ]
        return {
            "pages": self._render(
                book, wanted, label="answers" if which == "answers" else "questions"
            )
        }

    def _render(self, book: BookText, pages: Sequence[int], *, label: str) -> str:
        prompts = LearningPrompts.section("exercise_index_author")
        parts: list[str] = []
        for page in pages:
            lines = book.pages.get(page)
            if lines is None:
                parts.append(
                    LearningPrompts.render(
                        prompts["page_empty"],
                        label=label,
                        page=page + 1,
                    )
                )
                continue
            body = "\n".join(f"{index:>3}| {line.text}" for index, line in enumerate(lines, 1))
            header = prompts["page_questions"] if label == "questions" else prompts["page_answers"]
            parts.append(
                LearningPrompts.render(header, page=page + 1)
                + f"\n{body[: self._config.PAGE_CHARS]}"
            )
        return "\n\n".join(parts)

    def _try(self, spec: RuleSpec, inputs: BuildInputs, sample: RuleSample, scope: str) -> Any:
        if scope == "all":
            chapters = inputs.chapters
        elif scope == "sample":
            chapters = list(sample.chapters) or inputs.chapters
        else:
            chapters = [chapter for chapter in inputs.chapters if chapter.key == scope]
            if not chapters:
                return {"error": f"unknown chapter key {scope[:40]!r}"}
        try:
            runs = RuleRunner(self._config).run(
                spec, book=inputs.book, chapters=chapters, answers=inputs.answers
            )
        except RuleExecutionError as exc:
            return {"error": str(exc)}
        IndexAudit(self._config).check(runs, needs_answers=inputs.needs_answers)
        report = ExerciseIndexReport.chapters(
            runs, limit=self._config.REPORT_CHAPTERS, issues=self._config.REPORT_ISSUES
        )
        hints = self._hints(runs, inputs)
        if hints:
            report["hints"] = hints
        return report

    def _hints(self, runs: Sequence[ChapterRun], inputs: BuildInputs) -> list[str]:
        """What the model should look at next, from what went wrong (never a heading word of our own)."""
        prompts = LearningPrompts.section("exercise_index_author")
        hints: list[str] = []
        if not any(run.problems for run in runs) and inputs.candidates.pages:
            pages = [page.page_index + 1 for page in inputs.candidates.pages][:8]
            hints.append(LearningPrompts.render(prompts["hint_no_match"], pages=pages))
        duplicates = sum(
            1 for run in runs for issue in run.issues if issue.get("issue") == "duplicate_number"
        )
        if duplicates >= 2:
            hints.append(prompts["hint_duplicates"])
        return hints

    def _system(self, inputs: BuildInputs) -> str:
        config = self._config
        return LearningPrompts.render(
            LearningPrompts.text(("exercise_index_author", "system")),
            max_read_pages=config.MAX_READ_PAGES,
            max_tool_calls=config.MAX_TOOL_CALLS,
            try_by_call=config.TRY_BY_CALL,
            max_pattern_chars=config.MAX_PATTERN_CHARS,
            answer_number_required="（必填）" if inputs.needs_answers else "",
        )

    def _opening(self, inputs: BuildInputs, sample: RuleSample) -> str:
        prompts = LearningPrompts.section("exercise_index_author")
        outline = [
            {
                "key": chapter.key,
                "title": chapter.title[:60],
                "pages": [chapter.start_page + 1, chapter.end_page + 1],
            }
            for chapter in inputs.chapters[: self._config.REPORT_CHAPTERS]
        ]
        parts = [
            prompts["answers_present"] if inputs.answers.present else prompts["answers_absent"],
            prompts["tree_header"],
            "\n".join(inputs.candidates.tree_titles) or prompts["no_tree"],
            prompts["units_header"],
            json.dumps(outline, ensure_ascii=False),
            prompts["candidates_header"],
            json.dumps(inputs.candidates.compact(), ensure_ascii=False),
            LearningPrompts.render(
                prompts["sample_header"],
                chapters="、".join(chapter.key for chapter in sample.chapters)
                or prompts["no_sample"],
            ),
            "",
            self._render(inputs.book, sample.question_pages, label="questions"),
        ]
        if inputs.answers.book is not None and sample.answer_pages:
            parts.extend(
                ["", self._render(inputs.answers.book, sample.answer_pages, label="answers")]
            )
        return "\n".join(parts)


@dataclass
class ExtractionOutcome:
    spec: RuleSpec | None
    authoring: AuthoringResult | None
    runs: list[ChapterRun]
    candidates: BlockCandidates


class ExtractionPipeline:
    """Candidates, rule writing and self-check over one book; no storage, no JEV."""

    def __init__(
        self, writer: RuleWriter | None, config: type[ExerciseIndexConfig] = ExerciseIndexConfig
    ) -> None:
        self._writer = writer
        self._config = config

    def inputs(
        self, book: BookText, answers: AnswerRegion, *, skip: Sequence[tuple[int, int]] = ()
    ) -> BuildInputs:
        chapters = ChapterLayout().chapters(book, skip=skip)
        return BuildInputs(
            book=book,
            chapters=chapters,
            answers=answers,
            candidates=CandidateFinder(self._config).find(book, chapters),
            needs_answers=answers.present,
        )

    async def run(
        self, inputs: BuildInputs, *, cached_rules: Mapping[str, Any] | None = None
    ) -> ExtractionOutcome:
        spec: RuleSpec | None = None
        authoring: AuthoringResult | None = None
        if cached_rules is not None:
            try:
                spec = RuleSpec.parse(
                    cached_rules, needs_answers=inputs.needs_answers, config=self._config
                )
            except RuleSpecError:
                logger.warning("cached exercise rules no longer parse; rewriting them")
        if spec is None:
            if self._writer is None:
                authoring = AuthoringResult(spec=None, error="no_model")
            else:
                sample = SampleLocator(self._config).locate(
                    inputs.chapters, inputs.candidates, inputs.answers, inputs.book
                )
                authoring = await RuleAuthor(self._writer, self._config).author(inputs, sample)
                spec = authoring.spec
        if spec is None:
            runs = [
                ChapterRun(
                    chapter=chapter,
                    status=self._config.NEEDS_REVIEW,
                    issues=[{"issue": "no_rules"}],
                )
                for chapter in inputs.chapters
            ]
            return ExtractionOutcome(spec, authoring, runs, inputs.candidates)
        try:
            runs = await asyncio.to_thread(
                RuleRunner(self._config).run,
                spec,
                book=inputs.book,
                chapters=inputs.chapters,
                answers=inputs.answers,
            )
            IndexAudit(self._config).check(runs, needs_answers=inputs.needs_answers)
        except RuleExecutionError as exc:
            logger.warning("exercise rules hit a safety limit: %s", exc)
            runs = [
                ChapterRun(
                    chapter=chapter,
                    status=self._config.NEEDS_REVIEW,
                    issues=[{"issue": "regex_limit"}],
                )
                for chapter in inputs.chapters
            ]
        return ExtractionOutcome(spec, authoring, runs, inputs.candidates)


class ExtractionEvaluation:
    """Offline evaluation: run discovery, rule writing and the self-check over OCR markdown pages.

    For live tests from a script (no CLI): give the question book's pages (a mapping, a directory, one
    markdown file or a loader; see :class:`MarkdownBook`), optionally an answer book's pages or answer page ranges
    inside the question book, and a :class:`RuleWriter` (``TaskModelRuleWriter`` for a live run). The report is
    metadata only - chapter keys, page numbers, problem numbers and counts, numbering issues, answer match rates,
    statuses and tool-call counts - and never contains a line of book text. The rules are never part of it (a heading
    pattern can quote the book): after a run they are only in :attr:`last_rules`, an in-memory object a caller that
    needs them for debugging must handle itself and must not serialize alongside the report.
    """

    def __init__(
        self, writer: RuleWriter | None, config: type[ExerciseIndexConfig] = ExerciseIndexConfig
    ) -> None:
        self._pipeline = ExtractionPipeline(writer, config)
        self._config = config
        #: The rule spec of the last run (or ``None``); never written into the report.
        self.last_rules: RuleSpec | None = None

    async def evaluate(
        self,
        pages: Mapping[int, str] | str | Path | Callable[[], Mapping[int, str]],
        *,
        sections: Sequence[BookSection] | None = None,
        answer_pages: Mapping[int, str]
        | str
        | Path
        | Callable[[], Mapping[int, str]]
        | None = None,
        answer_sections: Sequence[BookSection] | None = None,
        answer_page_ranges: Sequence[tuple[int, int]] = (),
    ) -> dict[str, Any]:
        book = MarkdownBook.load(pages, document_key="questions", sections=sections)
        skip: tuple[tuple[int, int], ...] = ()
        if answer_pages is not None:
            answers = AnswerRegion(
                book=MarkdownBook.load(
                    answer_pages, document_key="answers", sections=answer_sections
                )
            )
        elif answer_page_ranges:
            skip = tuple((int(a), int(b)) for a, b in answer_page_ranges)
            answers = AnswerRegion(book=book, spans=skip)
        else:
            answers = AnswerRegion(book=None)
        started = time.monotonic()
        inputs = self._pipeline.inputs(book, answers, skip=skip)
        outcome = await self._pipeline.run(inputs)
        report = ExerciseIndexReport.chapters(
            outcome.runs, limit=10_000, issues=self._config.REPORT_ISSUES
        )
        authoring = outcome.authoring
        report.update(
            {
                "pages": len(book.pages),
                "tree_nodes": len(book.sections),
                "units": len(inputs.chapters),
                "candidate_pages": [page.page_index + 1 for page in outcome.candidates.pages],
                "recurring_headings": len(outcome.candidates.recurring),
                "rules_written": outcome.spec is not None,
                "block_mode": outcome.spec.block_mode if outcome.spec is not None else "",
                "tool_calls": authoring.calls if authoring else 0,
                "tools": list(authoring.tools) if authoring else [],
                "submitted": bool(authoring.submitted) if authoring else False,
                "empty_reply_retries": authoring.retries if authoring else 0,
                "error": authoring.error if authoring else "",
                "seconds": round(time.monotonic() - started, 2),
            }
        )
        self.last_rules = outcome.spec
        return report


# --- difficulty ---------------------------------------------------------------------------------


JevCaller = Callable[[dict[str, Any]], Awaitable[Mapping[str, Any]]]


class ChapterDifficulty:
    """One JEV request labels a whole chapter's problems with a 1-5 level."""

    def __init__(
        self,
        jev: JevCaller | None,
        *,
        model: str,
        config: type[ExerciseIndexConfig] = ExerciseIndexConfig,
    ) -> None:
        self._jev = jev
        self._model = model
        self._config = config

    async def label(self, run: ChapterRun, *, title: str) -> None:
        from deeptutor.learning.book_exercise import BookExerciseConfig

        problems = [problem for problem in run.problems if problem.posable]
        size = max(1, int(self._config.MAX_DIFFICULTY_PER_CALL))
        for start in range(0, len(problems), size):
            batch = problems[start : start + size]
            levels = await self._ask(batch, title=title)
            for index, problem in enumerate(batch):
                level = (levels or {}).get(index)
                if level is None:
                    problem.level = BookExerciseConfig.FALLBACK_LEVEL
                    problem.difficulty_source = "fallback"
                else:
                    problem.level = level
                    problem.difficulty_source = "jev"

    async def _ask(self, batch: Sequence[ExtractedProblem], *, title: str) -> dict[int, int] | None:
        from deeptutor.learning import fill_blank_jev
        from deeptutor.learning.book_exercise import BookExerciseConfig

        jev = self._jev
        if jev is None:
            return None
        body = self._difficulty_body(batch, title=title)
        try:
            response = await fill_blank_jev.call(jev, body)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - an unlabelled chapter is still a usable chapter
            logger.warning("exercise difficulty: JEV unavailable (%s)", type(exc).__name__)
            return None
        answers = response.get("answers") if isinstance(response, Mapping) else None
        if not isinstance(answers, Mapping):
            return None
        out: dict[int, int] = {}
        span = BookExerciseConfig.MAX_LEVEL - BookExerciseConfig.MIN_LEVEL
        for index in range(len(batch)):
            answer = answers.get(f"d{index + 1}")
            score = answer.get("score") if isinstance(answer, Mapping) else None
            if isinstance(score, bool) or not isinstance(score, (int, float)) or score != score:
                continue
            out[index] = BookExerciseConfig.MIN_LEVEL + min(span, max(0, round(float(score))))
        return out

    def _difficulty_body(
        self,
        batch: Sequence[ExtractedProblem],
        *,
        title: str,
    ) -> dict[str, Any]:
        from deeptutor.learning import fill_blank_jev
        from deeptutor.learning.book_exercise import BookExerciseConfig

        prompts = LearningPrompts.section("exercise_index_difficulty")
        limit = int(fill_blank_jev.JevPrompts.state_limit())
        stems = [" ".join(problem.stem.split()) for problem in batch]
        stem_cap = int(self._config.DIFFICULTY_STEM_CHARS)
        while True:
            lines = [
                prompts["note"],
                LearningPrompts.render(prompts["chapter"], title=title),
                "",
            ]
            for index, problem in enumerate(batch, 1):
                lines.append(
                    LearningPrompts.render(
                        prompts["problem"],
                        index=index,
                        number=problem.number,
                        stem=stems[index - 1][:stem_cap],
                    )
                )
            state = "\n".join(lines)
            if len(state) <= limit or stem_cap == 0:
                break
            # A full batch times DIFFICULTY_STEM_CHARS can exceed the wire budget.
            # Shrink every stem together so all problems stay in the one request.
            overflow = len(state) - limit
            stem_cap = max(0, stem_cap - max(1, overflow // max(1, len(batch)) + 1))
        state = state[:limit]
        questions = {
            f"d{index}": {
                "type": "score",
                "instructions": LearningPrompts.render(
                    prompts["question"],
                    index=index,
                ),
                "criteria": list(BookExerciseConfig.difficulty_anchors()),
            }
            for index in range(1, len(batch) + 1)
        }
        return {"model": self._model, "state": state, "questions": questions}


# --- reading books ------------------------------------------------------------------------------


@runtime_checkable
class BookTextReader(Protocol):
    """Read one indexed document's OCR text and chapter tree; and its current OCR fingerprint."""

    def read(self, kb_name: str, document_key: str) -> BookText | None: ...

    def fingerprint(self, kb_name: str, document_key: str) -> str | None: ...


class FulltextIndexBookText:
    """Production reader over a library's published ``fulltext_index`` index and its chapter tree (read-only).

    The libraries are the administrator's (question sources bind administrator books). The fingerprint is the
    document's source digest plus the parser signature of the OCR run, so a re-OCR of the same file changes it.
    """

    def _resource(self, kb_name: str) -> Any:
        from types import SimpleNamespace

        from deeptutor.access.knowledge import admin_kb_manager

        kb_dir = Path(admin_kb_manager().get_knowledge_base_path(kb_name))
        return SimpleNamespace(name=kb_dir.name, base_dir=kb_dir.parent)

    def _database(self, resource: Any) -> tuple[Any, Any]:
        from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
        from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

        _root, storage_dir, _cache = TreeCatalogBuilder._paths(resource)
        return storage_dir, storage.database_path(storage_dir)

    def fingerprint(self, kb_name: str, document_key: str) -> str | None:
        from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
        from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
        from deeptutor.services.rag.source_pages import parse_artifacts_dir

        resource = self._resource(kb_name)
        storage_dir, database = self._database(resource)
        connection = storage.connect_database(database)
        try:
            digests = [
                str(row[0])
                for row in connection.execute(
                    "SELECT DISTINCT source_digest FROM chunks WHERE document_key = ?",
                    (document_key,),
                )
            ]
        finally:
            connection.close()
        if not digests:
            return None
        record = (
            storage.read_parse_signatures(
                parse_artifacts_dir(TreeCatalogBuilder._kb_dir(resource))
            ).get(document_key)
            or {}
        )
        digest = digests[0] if len(digests) == 1 else str(record.get("source_digest") or "")
        if digest not in digests:
            digest = sorted(digests)[0]
        signature = (
            str(record.get("parser_signature") or "")
            if record.get("source_digest") == digest
            else ""
        )
        return f"{digest}:{signature}"

    def read(self, kb_name: str, document_key: str) -> BookText | None:
        from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
        from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

        fingerprint = self.fingerprint(kb_name, document_key)
        if fingerprint is None:
            return None
        digest = fingerprint.split(":", 1)[0]
        resource = self._resource(kb_name)
        _storage_dir, database = self._database(resource)
        connection = storage.connect_database(database)
        try:
            rows = connection.execute(
                "SELECT id, page_index, content FROM chunks "
                "WHERE document_key = ? AND source_digest = ? AND page_index IS NOT NULL ORDER BY page_index, id",
                (document_key, digest),
            ).fetchall()
        finally:
            connection.close()
        grouped: dict[int, list[tuple[str, str]]] = {}
        for chunk_id, page_index, content in rows:
            grouped.setdefault(int(page_index), []).append((str(chunk_id), str(content or "")))
        pages = {index: PageTextAssembler.lines(index, chunks) for index, chunks in grouped.items()}
        sections: list[BookSection] = []
        try:
            catalog = TreeCatalogBuilder.document_sections(resource, document_key)
        except Exception:  # noqa: BLE001 - no tree means one whole-book unit, not a failed build
            logger.warning("exercise index: chapter tree unavailable", exc_info=True)
            catalog = None
        for item in catalog.sections if catalog is not None else ():
            start, end = item.get("start_page"), item.get("end_page")
            if isinstance(start, int) and isinstance(end, int):
                sections.append(
                    BookSection(
                        title=str(item.get("title") or ""),
                        start_page=start,
                        end_page=end,
                        level=int(item.get("level") or 1),
                    )
                )
        return BookText(
            document_key=document_key,
            fingerprint=fingerprint,
            sections=tuple(sections),
            pages=pages,
        )


class TaskModelRuleWriter:
    """Production :class:`RuleWriter`: the task model pinned for ``exercise_rules`` (JSON replies)."""

    async def reply(self, messages: list[dict[str, str]]) -> str:
        from deeptutor.services.llm import complete
        from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope

        with task_llm_scope(TaskKind.EXERCISE_RULES):
            # Thinking off: a reasoning model spent the whole budget thinking and returned no content in live runs.
            return await complete(
                prompt="",
                messages=messages,
                temperature=0.0,
                max_tokens=ExerciseIndexConfig.REPLY_MAX_TOKENS,
                max_retries=1,
                response_format={"type": "json_object"},
                reasoning_effort="none",
            )


# --- the build ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexTarget:
    """What the builder needs to know about one source (any enabled state)."""

    source_id: str
    kb_name: str
    document_key: str
    kind: str = "textbook"
    solution_kb_name: str = ""
    solution_document_key: str = ""
    answer_pages: tuple[tuple[int, int], ...] = ()
    include_answers: bool = False

    @property
    def has_solution_book(self) -> bool:
        return bool(self.solution_kb_name and self.solution_document_key)

    @property
    def config_hash(self) -> str:
        """Everything about the source that changes what is extracted; a change makes the index stale."""
        payload = json.dumps(
            [
                ExerciseIndexConfig.RULES_VERSION,
                self.kb_name,
                self.document_key,
                self.solution_kb_name if self.has_solution_book else "",
                self.solution_document_key if self.has_solution_book else "",
                [list(pair) for pair in self.answer_pages],
                bool(self.include_answers),
            ],
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]

    @classmethod
    def of(cls, source: Any) -> IndexTarget:
        return cls(
            source_id=str(getattr(source, "source_id", "")),
            kind=str(getattr(source, "kind", "") or "textbook"),
            kb_name=str(getattr(source, "kb_name", "")),
            document_key=str(getattr(source, "document_key", "")),
            solution_kb_name=str(getattr(source, "solution_kb_name", "") or ""),
            solution_document_key=str(getattr(source, "solution_document_key", "") or ""),
            answer_pages=tuple(
                (int(a), int(b)) for a, b in getattr(source, "answer_pages", ()) or ()
            ),
            include_answers=bool(getattr(source, "include_answers", False)),
        )

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> IndexTarget:
        return cls(
            source_id=str(row["source_id"]),
            kind=str(row.get("kind") or "textbook"),
            kb_name=str(row.get("kb_name") or ""),
            document_key=str(row.get("document_key") or ""),
            solution_kb_name=str(row.get("solution_kb_name") or ""),
            solution_document_key=str(row.get("solution_document_key") or ""),
            answer_pages=tuple(
                (int(a), int(b)) for a, b in row.get("answer_page_index_ranges") or []
            ),
            include_answers=bool(row.get("exercises_include_answers")),
        )


class ExerciseIndexBuilder:
    """Build (or confirm) one source's exercise index and write it to the question bank."""

    def __init__(
        self,
        *,
        store: Any,
        books: BookTextReader,
        writer: RuleWriter | None,
        jev: JevCaller | None = None,
        jev_model: str = "",
        config: type[ExerciseIndexConfig] = ExerciseIndexConfig,
    ) -> None:
        self.store = store
        self._books = books
        self._pipeline = ExtractionPipeline(writer, config)
        #: This builder's claim on a source while it builds (host, process, instance).
        self._owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._jev = jev
        self._jev_model = jev_model
        self._config = config

    async def build(self, target: IndexTarget, *, force: bool = False) -> dict[str, Any]:
        """The source's summary after the build; a fresh index is left untouched unless *force*."""
        if not target.kb_name or not target.document_key:
            return await self._write_failed(target, "", "", "no_book")
        try:
            book = await asyncio.to_thread(self._books.read, target.kb_name, target.document_key)
        except Exception:  # noqa: BLE001 - an unreadable library is a status
            logger.warning(
                "exercise index: book unreadable for %s", target.source_id, exc_info=True
            )
            book = None
        if book is None or not book.pages:
            return await self._write_failed(target, "", "", "book_not_indexed")
        answers, answer_fingerprint, answer_error = await self._answers(target, book)
        header = await asyncio.to_thread(self.store.exercise_index_header, target.source_id)
        if (
            not force
            and header is not None
            and header.get("status") == self._config.READY
            and header.get("config_hash") == target.config_hash
            and header.get("fingerprint") == book.fingerprint
            and header.get("answer_fingerprint") == answer_fingerprint
        ):
            return dict(header.get("summary") or {})
        claimed = await asyncio.to_thread(
            self.store.claim_exercise_build,
            target.source_id,
            owner=self._owner,
            config_hash=target.config_hash,
            stale_after=self._config.BUILD_STALE_SECONDS,
        )
        if not claimed:
            # Another worker is building this source right now.
            return dict((header or {}).get("summary") or {})
        try:
            return await self._build(target, book, answers, answer_fingerprint, answer_error)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed build is a status, never a crash of the server
            logger.warning(
                "exercise index build failed for %s (%s)",
                target.source_id,
                type(exc).__name__,
                exc_info=True,
            )
            return await self._write_failed(
                target, book.fingerprint, answer_fingerprint, "build_failed", claimed=True
            )

    async def _answers(self, target: IndexTarget, book: BookText) -> tuple[AnswerRegion, str, str]:
        if target.has_solution_book:
            try:
                answer_book = await asyncio.to_thread(
                    self._books.read, target.solution_kb_name, target.solution_document_key
                )
            except Exception:  # noqa: BLE001 - reported in the summary
                answer_book = None
            if answer_book is None or not answer_book.pages:
                return AnswerRegion(book=None), "", "answer_book_not_indexed"
            return AnswerRegion(book=answer_book), answer_book.fingerprint, ""
        if target.include_answers and target.answer_pages:
            return AnswerRegion(book=book, spans=tuple(target.answer_pages)), book.fingerprint, ""
        if target.include_answers:
            # 「答案在这本书里」 with no answer pages would make the whole book an answer source: refuse it (the
            # form and the API require a range; this guards older rows) and pose without answers.
            return AnswerRegion(book=None), "", "answer_pages_required"
        return AnswerRegion(book=None), "", ""

    async def _build(
        self,
        target: IndexTarget,
        book: BookText,
        answers: AnswerRegion,
        answer_fingerprint: str,
        answer_error: str,
    ) -> dict[str, Any]:
        skip = tuple(target.answer_pages) if target.include_answers else ()
        inputs = self._pipeline.inputs(book, answers, skip=skip)
        rules_key = self.rules_key(target, book.fingerprint, answer_fingerprint)
        cached = await asyncio.to_thread(self.store.exercise_rules, rules_key)
        outcome = await self._pipeline.run(inputs, cached_rules=cached)
        if outcome.spec is not None and outcome.authoring is not None:
            await asyncio.to_thread(
                self.store.put_exercise_rules,
                rules_key,
                kb_name=target.kb_name,
                document_key=target.document_key,
                fingerprint=book.fingerprint,
                rules=outcome.spec.to_json(),
            )
        runs = outcome.runs
        difficulty = ChapterDifficulty(self._jev, model=self._jev_model, config=self._config)
        for run in runs:
            if run.status == self._config.OK:
                await difficulty.label(run, title=run.chapter.title)
        authoring = outcome.authoring
        summary = {
            **ExerciseIndexReport.summary(runs),
            "rules_calls": authoring.calls if authoring is not None else 0,
            "rules_cached": authoring is None and outcome.spec is not None,
            **({"answer_error": answer_error} if answer_error else {}),
        }
        ready = outcome.spec is not None
        await asyncio.to_thread(
            self.store.replace_exercise_index,
            target.source_id,
            owner=self._owner,
            header={
                "status": self._config.READY if ready else self._config.FAILED,
                "config_hash": target.config_hash,
                "fingerprint": book.fingerprint,
                "answer_fingerprint": answer_fingerprint,
                "rules_key": rules_key if ready else "",
                "summary": summary,
                "error": "" if ready else (authoring.error if authoring else "no_rules"),
            },
            chapters=[
                {
                    "chapter_key": run.chapter.key,
                    "title": run.chapter.title,
                    "ordinal": run.chapter.ordinal,
                    "page_start": run.chapter.start_page,
                    "page_end": run.chapter.end_page,
                    "status": run.status,
                    "problem_count": sum(1 for problem in run.problems if not problem.needs_review),
                    "answer_count": run.answered,
                    "issues": run.issues[: self._config.REPORT_ISSUES],
                }
                for run in runs
            ],
            problems=[
                {
                    "chapter_key": run.chapter.key,
                    "number": run.qualified_number(problem),
                    "ordinal": problem.ordinal,
                    "block": problem.block,
                    "page_start": problem.page_start,
                    "page_end": problem.page_end,
                    "chunk_ids": problem.chunk_ids,
                    "stem": problem.stem,
                    "answer": problem.answer,
                    "answer_page": problem.answer_page,
                    "level": problem.level,
                    "difficulty_source": problem.difficulty_source,
                    "posable": problem.posable,
                }
                for run in runs
                if run.status == self._config.OK
                for problem in run.problems
                if not problem.needs_review
            ],
        )
        return summary

    @staticmethod
    def rules_key(target: IndexTarget, fingerprint: str, answer_fingerprint: str) -> str:
        """Rules belong to a book's OCR version and to where its answers are, not to one source row."""
        payload = json.dumps(
            [
                ExerciseIndexConfig.RULES_VERSION,
                target.kb_name,
                target.document_key,
                fingerprint,
                target.solution_kb_name if target.has_solution_book else "",
                target.solution_document_key if target.has_solution_book else "",
                answer_fingerprint,
                bool(target.include_answers),
                [list(pair) for pair in target.answer_pages],
            ],
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    async def _write_failed(
        self,
        target: IndexTarget,
        fingerprint: str,
        answer_fingerprint: str,
        error: str,
        *,
        claimed: bool = False,
    ) -> dict[str, Any]:
        summary = {
            "chapters": 0,
            "problems": 0,
            "answers_matched": 0,
            "needs_review": [],
            "no_exercises": 0,
        }
        await asyncio.to_thread(
            self.store.replace_exercise_index,
            target.source_id,
            owner=self._owner if claimed else None,
            header={
                "status": self._config.FAILED,
                "config_hash": target.config_hash,
                "fingerprint": fingerprint,
                "answer_fingerprint": answer_fingerprint,
                "rules_key": "",
                "summary": summary,
                "error": error,
            },
            chapters=[],
            problems=[],
        )
        return summary


class ExerciseIndexJobs:
    """Process-local background builds: one in flight per source, a rerun queued when asked again meanwhile.

    The admin routes schedule a build after a source is registered or changed; the picker schedules one when the
    cached index is stale (the book was re-OCR'd). A build is a no-op when the cached index is still fresh.
    """

    _process: ExerciseIndexJobs | None = None

    def __init__(self, builder_factory: Callable[[], ExerciseIndexBuilder] | None = None) -> None:
        self._factory = builder_factory or self._production_builder
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._again: set[str] = set()
        self._gate: asyncio.Semaphore | None = None

    @classmethod
    def process(cls) -> ExerciseIndexJobs:
        if cls._process is None:
            cls._process = cls()
        return cls._process

    @classmethod
    def bind_process(cls, jobs: ExerciseIndexJobs | None) -> None:
        cls._process = jobs

    def schedule(self, source_id: str) -> bool:
        """Queue a build of *source_id*; ``False`` when there is no running loop to run it on."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        running = self._tasks.get(source_id)
        if running is not None and not running.done():
            self._again.add(source_id)
            return True
        task = loop.create_task(self._run(source_id))
        self._tasks[source_id] = task
        task.add_done_callback(lambda _task, key=source_id: self._done(key))
        return True

    async def wait(self, source_id: str) -> None:
        """Tests and tools: wait until the source's queued builds are finished."""
        while True:
            task = self._tasks.get(source_id)
            if task is None and source_id not in self._again:
                return
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0)

    def _done(self, source_id: str) -> None:
        self._tasks.pop(source_id, None)
        if source_id in self._again:
            self._again.discard(source_id)
            self.schedule(source_id)

    async def _run(self, source_id: str) -> None:
        if self._gate is None:
            self._gate = asyncio.Semaphore(max(1, int(ExerciseIndexConfig.MAX_CONCURRENT_BUILDS)))
        async with self._gate:
            try:
                builder = self._factory()
                row = await asyncio.to_thread(builder.store.exercise_target, source_id)
                if row is None:
                    return
                await builder.build(IndexTarget.from_row(row))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a background job never takes the server down
                logger.warning("exercise index job for %s failed", source_id, exc_info=True)

    @staticmethod
    def _production_builder() -> ExerciseIndexBuilder:
        from deeptutor.learning import fill_blank_jev
        from deeptutor.learning.qbank.store import QuestionBankStore

        try:
            jev = fill_blank_jev.default_client()
        except Exception:  # noqa: BLE001 - difficulty then falls back to the middle level
            jev = None
        return ExerciseIndexBuilder(
            store=QuestionBankStore(),
            books=FulltextIndexBookText(),
            writer=TaskModelRuleWriter(),
            jev=jev,
            jev_model=fill_blank_jev.model_name(),
        )


__all__ = [
    "AnswerRegion",
    "BlockCandidates",
    "BookLine",
    "BookSection",
    "BookText",
    "BookTextReader",
    "CandidateFinder",
    "AnswerChapters",
    "ChapterDifficulty",
    "ChapterLayout",
    "ChapterNumber",
    "ChapterRun",
    "ExerciseIndexBuilder",
    "ExerciseIndexConfig",
    "ExerciseIndexJobs",
    "ExerciseIndexReport",
    "ExtractedProblem",
    "ExtractionEvaluation",
    "ExtractionPipeline",
    "IndexAudit",
    "IndexChapter",
    "IndexTarget",
    "MarkdownBook",
    "PageTextAssembler",
    "RuleAuthor",
    "RuleExecutionError",
    "RuleRunner",
    "RuleSpec",
    "RuleSpecError",
    "RuleWriter",
    "SafePattern",
    "SampleLocator",
    "TaskModelRuleWriter",
    "FulltextIndexBookText",
]
