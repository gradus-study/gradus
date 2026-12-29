"""Deterministic locator for position-style exercise questions.

A question such as "第一章习题第 2 题", "Exercise 1.A.9" or "Chapter 2 exercise 5"
names a chapter and an exercise number. The locator parses both and offers the
exercise-section chunks of every document whose heading names that chapter; it
never adds a book the heading text does not match. The candidates still go
through JEV like any other pool member.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

_CN_DIGITS = {
    "〇": 0,
    "零": 0,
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
_NUM = r"(?:[0-9]+|[〇零一二两三四五六七八九十百]+)"


def _to_int(token: str) -> int | None:
    """Parse an Arabic or a simple Chinese numeral (up to 999)."""
    text = str(token or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    total = 0
    current = 0
    for char in text:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
        else:
            return None
    total += current
    return total if total > 0 else None


@dataclass(frozen=True, slots=True)
class PositionRef:
    """Chapter number, exercise number and optional exercise subsection label."""

    chapter: int
    number: int
    section: str | None


class PositionParser:
    """Recognise "chapter + exercise number" questions in Chinese and English."""

    _EN_SECTIONED = re.compile(
        r"\bexercises?\s*(\d+)\s*\.\s*([A-Za-z])\s*\.\s*(\d+)\b", re.IGNORECASE
    )
    # A bare "exercise 1.5" (no chapter word, no subsection label)
    # is not a position question, so there is no "exercise N.M" pattern.
    _EN_CHAPTER_FIRST = re.compile(
        r"\bchapter\s*(\d+)\b[^0-9]{0,24}?\bexercises?\s*(?:no\.?\s*|#\s*)?(\d+)\b(?!\s*\.\s*\d)",
        re.IGNORECASE,
    )
    _EN_EXERCISE_FIRST = re.compile(
        r"\bexercises?\s*(?:no\.?\s*|#\s*)?(\d+)\s+(?:in|of|from)\s+chapter\s*(\d+)\b",
        re.IGNORECASE,
    )
    _ZH_CHAPTER = re.compile(rf"第\s*({_NUM})\s*章")
    # The number must follow 习题/练习 and must not be a section
    # (第3节), chapter, page, or the first part of "2.3".
    _ZH_CONTEXT = re.compile(r"习题|练习")
    _NOT_AFTER = r"(?![0-9〇零一二两三四五六七八九十百])(?!\s*[.．]\s*[0-9])(?!\s*[节章页])"
    _ZH_NUMBER = (
        re.compile(rf"(?:习题|练习)\s*第?\s*({_NUM}){_NOT_AFTER}"),
        re.compile(rf"第\s*({_NUM})\s*题"),
    )

    # "习题 N.M 第 K 题" and "Exercise N.M #K" name chapter N and
    # exercise K; M is not used, every exercise row of chapter N
    # goes to JEV under the 8-seat cap.
    _ZH_DOTTED = re.compile(r"习题\s*([0-9]+)\s*[.．]\s*[0-9]+\s*第\s*([0-9]+)\s*题")
    _EN_DOTTED = re.compile(
        r"\bexercises?\s*([0-9]+)\s*\.\s*[0-9]+\s*(?:#\s*|no\.?\s*)([0-9]+)\b",
        re.IGNORECASE,
    )
    # "1C 习题第 24 题" -> chapter 1, exercise 24, subsection C.
    _ZH_LETTERED = re.compile(r"(?<![0-9A-Za-z])([0-9]+)([A-Z])\s*习题\s*第\s*([0-9]+)\s*题")

    @classmethod
    def parse(cls, text: str) -> PositionRef | None:
        value = str(text or "")
        # The forms of ``_parse_existing`` are tried first, so an explicit chapter
        # ("第三章 习题 2.3 第 5 题" -> chapter 3) keeps that result.
        return cls._parse_existing(value) or cls._parse_added(value)

    @classmethod
    def _parse_added(cls, value: str) -> PositionRef | None:
        found = cls._ZH_DOTTED.search(value)
        if found is not None:
            return PositionRef(int(found.group(1)), int(found.group(2)), None)
        found = cls._EN_DOTTED.search(value)
        if found is not None:
            return PositionRef(int(found.group(1)), int(found.group(2)), None)
        found = cls._ZH_LETTERED.search(value)
        if found is not None:
            return PositionRef(int(found.group(1)), int(found.group(3)), found.group(2))
        return None

    @classmethod
    def _parse_existing(cls, value: str) -> PositionRef | None:
        found = cls._EN_SECTIONED.search(value)
        if found is not None:
            return PositionRef(int(found.group(1)), int(found.group(3)), found.group(2).upper())
        found = cls._EN_CHAPTER_FIRST.search(value)
        if found is not None:
            return PositionRef(int(found.group(1)), int(found.group(2)), None)
        found = cls._EN_EXERCISE_FIRST.search(value)
        if found is not None:
            return PositionRef(int(found.group(2)), int(found.group(1)), None)
        return cls._parse_zh(value)

    @classmethod
    def _parse_zh(cls, value: str) -> PositionRef | None:
        chapter_match = cls._ZH_CHAPTER.search(value)
        if chapter_match is None:
            return None
        chapter = _to_int(chapter_match.group(1))
        if chapter is None:
            return None
        rest = value[chapter_match.end() :]
        if cls._ZH_CONTEXT.search(rest) is None:
            return None
        for pattern in cls._ZH_NUMBER:
            found = pattern.search(rest)
            if found is not None:
                number = _to_int(found.group(1))
                if number is not None:
                    return PositionRef(chapter, number, None)
        return None


class PositionMatcher:
    """Match exercise-section rows for one ``PositionRef``."""

    _EXERCISE = re.compile(r"习题|练习|exercises?", re.IGNORECASE)
    _ZH_CHAPTER = re.compile(rf"第\s*({_NUM})\s*章")
    _EN_CHAPTER = re.compile(r"\bchapter\s*(\d+)\b", re.IGNORECASE)

    def __init__(self, ref: PositionRef) -> None:
        self.ref = ref
        number = int(ref.number)
        self._number = re.compile(rf"(?<![0-9.]){number}\s*[.、．](?![0-9])|第\s*{number}\s*题")
        self._section_token = None
        self._chapter_section = None
        if ref.section:
            label = re.escape(str(ref.section))
            self._section_token = re.compile(rf"(?<![A-Za-z0-9]){label}(?![A-Za-z0-9])")
            self._chapter_section = re.compile(
                rf"(?<![0-9]){int(ref.chapter)}\s*\.\s*{label}(?![A-Za-z0-9])"
            )

    @staticmethod
    def heading(row: dict[str, Any]) -> str:
        """Section metadata plus the first content line."""
        content = str(row.get("content") or "")
        first_line = content.strip().split("\n", 1)[0] if content.strip() else ""
        return f"{row.get('section') or ''}\n{first_line}"

    def _has_chapter(self, heading: str) -> bool:
        for found in self._ZH_CHAPTER.finditer(heading):
            if _to_int(found.group(1)) == self.ref.chapter:
                return True
        for found in self._EN_CHAPTER.finditer(heading):
            if int(found.group(1)) == self.ref.chapter:
                return True
        # "Exercises 1.A" names chapter 1 through its subsection label.
        return bool(self._chapter_section is not None and self._chapter_section.search(heading))

    def names_any_chapter(self, heading: str) -> bool:
        """Whether a heading carries any chapter number at all."""
        return bool(self._ZH_CHAPTER.search(heading) or self._EN_CHAPTER.search(heading))

    def matches(self, row: dict[str, Any]) -> bool:
        heading = self.heading(row)
        if not self._EXERCISE.search(heading) or not self._has_chapter(heading):
            return False
        if self._section_token is not None:
            return bool(self._section_token.search(heading))
        return True

    def names_number(self, row: dict[str, Any]) -> bool:
        return bool(self._number.search(str(row.get("content") or "")))


def parse_position(text: str) -> PositionRef | None:
    """Return the chapter/exercise reference, or ``None`` without both numbers."""
    return PositionParser.parse(text)


class ChapterMapper:
    """Map one document's exercise rows to chapters.

    Each document is read on its own; the question only supplies the chapter and
    exercise numbers, so no other book is ever guessed. Methods, in order:

    - ``heading``: the heading names the chapter.
    - ``numbered_line``: the heading opens with ``习题 N.M`` / ``习题N`` /
      ``Exercises N.M`` / ``Exercises NB`` (or ``练习``), read as chapter N
      (a letter after N is the subsection label).
    - ``run_order``: only for a document whose exercise headings carry no
      chapter number at all (Rudin's ``EXERCISES``), the k-th run of
      exercise-section rows in reading order (consecutive integer row ids)
      is chapter k.
    - ``exercise_section``: a row of an exercise section found
      by ``ExerciseSectionScanner`` whose ``exercise_chapter`` (and, with a
      subsection label, ``exercise_label``) names the chapter.
    """

    _NUMBERED = re.compile(
        r"^\s*#*\s*(?:习题|练习|exercises?)\s*([0-9]+)"
        r"(?:\s*[.．]?\s*([A-Za-z])(?![A-Za-z])|\s*[.．]\s*[0-9]+)?",
        re.IGNORECASE,
    )
    _EXERCISE_SECTION = re.compile(r"习题|练习|exercises?", re.IGNORECASE)

    def __init__(self, matcher: PositionMatcher) -> None:
        self.matcher = matcher
        self.ref = matcher.ref

    def _numbered(self, row: dict[str, Any]) -> tuple[int, str | None] | None:
        for line in PositionMatcher.heading(row).split("\n"):
            found = self._NUMBERED.match(line)
            if found is not None:
                return int(found.group(1)), found.group(2)
        return None

    def _numbered_matches(self, row: dict[str, Any]) -> bool:
        numbered = self._numbered(row)
        if numbered is None or numbered[0] != self.ref.chapter:
            return False
        if self.ref.section:
            return numbered[1] is not None and numbered[1].upper() == self.ref.section.upper()
        return True

    def _section_matches(self, row: dict[str, Any]) -> bool:
        chapter = row.get("exercise_chapter")
        if isinstance(chapter, bool) or not isinstance(chapter, int) or chapter != self.ref.chapter:
            return False
        if self.ref.section:
            return str(row.get("exercise_label") or "").upper() == self.ref.section.upper()
        return True

    def _run_chapters(self, rows: Sequence[dict[str, Any]]) -> dict[int, int]:
        """Row position -> chapter by service ordinal runs."""
        marked = [
            (int(row["ordinal"]), position)
            for position, row in enumerate(rows)
            if isinstance(row.get("ordinal"), int)
            and not isinstance(row.get("ordinal"), bool)
            and self._EXERCISE_SECTION.search(str(row.get("section") or ""))
        ]
        marked.sort()
        chapters: dict[int, int] = {}
        run = 0
        previous: int | None = None
        for row_id, position in marked:
            if previous is None or row_id != previous + 1:
                run += 1
            chapters[position] = run
            previous = row_id
        return chapters

    def map_document(self, rows: Sequence[dict[str, Any]]) -> list[tuple[int, str]]:
        """``(position in rows, method)`` for the rows that match ``ref``."""
        matched: list[tuple[int, str]] = []
        has_chapter = False
        for position, row in enumerate(rows):
            heading = PositionMatcher.heading(row)
            if self.matcher.matches(row):
                matched.append((position, "heading"))
            elif self._numbered_matches(row):
                matched.append((position, "numbered_line"))
            elif self._section_matches(row):
                matched.append((position, "exercise_section"))
            if self.matcher.names_any_chapter(heading) or self._numbered(row) is not None:
                has_chapter = True
        if has_chapter or self.ref.section:
            return matched
        for position, chapter in self._run_chapters(rows).items():
            if chapter == self.ref.chapter:
                matched.append((position, "run_order"))
        return matched


def position_matches(
    rows: Sequence[dict[str, Any]],
    ref: PositionRef,
    *,
    per_document_limit: int = 8,
) -> list[tuple[dict[str, Any], str]]:
    """``(row copy, method)`` per matching exercise row, per document at most ``per_document_limit``.

    Per document, rows of the earlier mapping methods come before
    ``exercise_section`` rows; inside each, rows whose text names the exercise
    number come first, then reading order. Documents keep their first-appearance order.
    """
    matcher = PositionMatcher(ref)
    mapper = ChapterMapper(matcher)
    limit = max(0, int(per_document_limit))
    by_document: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for position, row in enumerate(rows):
        by_document.setdefault(str(row.get("document_key") or ""), []).append((position, row))
    picked: list[tuple[dict[str, Any], str]] = []
    for entries in by_document.values():
        document_rows = [row for _position, row in entries]
        # Rows found only through an exercise section rank after the
        # earlier methods inside the per-document cap, so they never displace them.
        ranked = sorted(
            mapper.map_document(document_rows),
            key=lambda item: (
                item[1] == "exercise_section",
                0 if matcher.names_number(document_rows[item[0]]) else 1,
                item[0],
            ),
        )
        picked.extend((dict(document_rows[index]), method) for index, method in ranked[:limit])
    return picked


def position_candidates(
    rows: Sequence[dict[str, Any]],
    ref: PositionRef,
    *,
    per_document_limit: int = 8,
) -> list[dict[str, Any]]:
    """Exercise rows of each document mapped to ``ref``'s chapter (copies, fields unchanged)."""
    return [
        row for row, _method in position_matches(rows, ref, per_document_limit=per_document_limit)
    ]


_ROW_COLUMNS = (
    "id, file_name, document_key, source_digest, page, page_label, page_index, "
    "section, locator_kind, content, block_ids, page_source, alignment_score, "
    "alignment_method, reference_text"
)


@dataclass(frozen=True, slots=True)
class ExerciseHeading:
    """An exercise heading found in a row: a heading line or an opening-text marker."""

    line: bool
    chapter: int | None
    label: str | None
    end: int


class ExerciseSectionScanner:
    """Exercise sections of page-located books whose rows carry no section.

    A *start* row has an empty section, is not a table of contents (three or more
    lines ending in a page number), has an exercise heading, and is followed by
    exercise-shaped content (an item ``1.`` / ``1)`` / ``1．`` / ``(1)`` / ``**1**``
    within 400 characters after the heading, or at the start of the next row). The
    heading is either

    - a heading line anywhere (``EXERCISES``, ``习题 2.1``, ``Exercises 3B``; a bare
      number above 30 such as ``Exercises 43`` is a page reference and is refused), or
    - in the first 160 characters, 习题/练习 opening a line or following a non-Chinese
      tag (not inside a Chinese sentence such as 满足习题 1.2), a line-opening
      Exercises/EXERCISES, or an in-line ``Exercises 1.1`` / ``Exercises 3B``.

    The following rows of the same document with an empty section continue the
    section until a stop: another chapter's 第N章 / ``Chapter N`` in the first 160
    characters; a heading line (at most 60 characters) such as ``Chapter N``,
    ``2 BASIC TOPOLOGY``, ``1B Title``, 第N节, §, a numbered or markdown section
    title; a row opening with an all-capital title (a chapter start page); a
    numbered statement of body text (``3.1 Theorem``, ``定理 3.1``); 本章学习要点,
    小结, 复习题 opening a block; an exercise heading of another chapter; a row with
    a section label; a row that opens a new page without any exercise item; or the
    caps ``MAX_PAGES`` / ``MAX_ROWS``.

    Every row of a section carries ``exercise_chapter`` (the number of a numbered
    heading; in a document whose heading-line sections are all unnumbered, the
    k-th heading-line section is chapter k; else ``None``) and ``exercise_label``
    (a subsection letter such as ``B`` of ``Exercises 3B``, else ``None``).
    """

    LEAD_CHARS = 160
    SHAPE_CHARS = 400
    MAX_PAGES = 10
    MAX_ROWS = 80
    TOC_LINES = 3
    MAX_HEADING_NUMBER = 30
    STOP_LINE_CHARS = 60
    _LABEL = r"(?:([0-9]+)[ \t]*(?:[.．][ \t]*[0-9]+|([A-Za-z])(?![A-Za-z]))?)?"
    _HEADING_LINE = re.compile(
        rf"^[ \t]*#*[ \t]*(?:习题|练习|思考题|(?i:exercises?))[ \t]*{_LABEL}[ \t]*[:：]?[ \t]*$",
        re.MULTILINE,
    )
    _LEAD_MARK = re.compile(
        rf"(?:习题|练习|思考题)[ \t]*{_LABEL}"
        rf"|^[ \t]*#*[ \t]*(?:EXERCISES|Exercises)\b[ \t]*{_LABEL}"
        r"|\b(?:EXERCISES|Exercises)[ \t]+([0-9]+)(?:[.．][0-9]+|([A-Z])\b)",
        re.MULTILINE,
    )
    _CJK_BEFORE = re.compile(r"[㐀-鿿（(，,、。；;：:]")
    _ITEM_ONE = re.compile(
        r"(?:^|\n)[ \t]*(?:\*\*1\*\*|[(（]1[)）]|1[ \t]*[.．、)）]|1[ \t]+[A-Z])"
    )
    # Any numbered or lettered exercise item after a line start or a space.
    _ITEM_ANY = re.compile(
        r"(?:^|\s)(?:\*\*[0-9]{1,2}\*\*|[(（][0-9a-z]{1,2}[)）]|[0-9]{1,2}[.．、)）]\s|[0-9]{1,2}[ \t]+[A-Z][a-z])"
    )
    _TOC_LINE = re.compile(r"\S.*\s[0-9]{1,4}\s*$")
    _ZH_CHAPTER = re.compile(rf"第\s*({_NUM})\s*章")
    _EN_CHAPTER = re.compile(r"\bchapter[ \t]+([0-9]+)\b", re.IGNORECASE)
    # Short heading lines of the next chapter or section.
    _STOP_LINE = re.compile(
        r"^(?:[ \t]*#*[ \t]*(?i:chapter)[ \t]+[0-9]+\b"
        r"|[ \t]*#*[ \t]*[0-9]{1,2}[ \t]+[A-Z][A-Z ,'’:\-]{3,}$"
        r"|[ \t]*#*[ \t]*[0-9]{1,2}[A-Z][ \t]+[A-Z][a-z]"
        rf"|[ \t]*#*[ \t]*(?:第[ \t]*{_NUM}[ \t]*节|§[ \t]*[0-9])"
        r"|[ \t]*#*[ \t]*[0-9]+(?:\.[0-9]+)+[ \t]+[A-Z][A-Za-z]+"
        r"|[ \t]*#*[ \t]*[0-9]+(?:\.[0-9]+)+[ \t]*[一-鿿]{2,16}[ \t]*$"
        r"|#{1,4}[ \t]+\S"
        # A ``6 Problems`` / ``Problems`` heading line ends an
        # exercise section (Real Analysis p114-116 rows are not ``5 Exercises``).
        r"|[ \t]*#*[ \t]*(?:[0-9]{1,2}[ \t]+)?(?i:problems)[ \t]*$)",
        re.MULTILINE,
    )
    # Body-text blocks that end an exercise section whatever their line length.
    _STOP_BLOCK = re.compile(
        r"^[ \t]*#*[ \t]*(?:[0-9]+(?:\.[0-9]+)+[ \t]*(?:Theorem|Definition|Lemma|Corollary|Proposition)\b"
        r"|(?:定理|定义|引理|推论|命题)[ \t]*[0-9]+(?:[.．][0-9]+)*"
        r"|(?:本章学习要点|本章小结|本章要点|小结|复习题|总习题))",
        re.MULTILINE,
    )
    _CAPS_TITLE = re.compile(r"^[ \t]*#*[ \t]*[A-Z][A-Z ,'’:\-]{8,}[ \t]*$")

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    @staticmethod
    def _empty_section(row: dict[str, Any]) -> bool:
        return not str(row.get("section") or "").strip()

    @staticmethod
    def _content(row: dict[str, Any]) -> str:
        return str(row.get("content") or "")

    def _is_toc(self, row: dict[str, Any]) -> bool:
        lines = self._content(row).split("\n")
        return sum(1 for line in lines if self._TOC_LINE.match(line)) >= self.TOC_LINES

    def _build(
        self, found: re.Match[str], line: bool, groups: tuple[int, ...]
    ) -> ExerciseHeading | None:
        number = next((found.group(i) for i in groups[0::2] if found.group(i)), None)
        letter = next((found.group(i) for i in groups[1::2] if found.group(i)), None)
        chapter = int(number) if number else None
        if chapter is not None and chapter > self.MAX_HEADING_NUMBER:
            return None
        return ExerciseHeading(line, chapter, letter.upper() if letter else None, found.end())

    def _lead_allowed(self, content: str, found: re.Match[str]) -> bool:
        before = content[: found.start()].rstrip(" \t")
        return not before or before.endswith("\n") or not self._CJK_BEFORE.match(before[-1])

    # A book-end answer key opens with ``Exercises 3.2 (p. 41)``, a heading
    # that points back to the page of the exercises; it is not an exercise section.
    ANSWER_KEY = re.compile(
        r"^[ \t]*#*[ \t]*(?:EXERCISES|Exercises|习题|练习)[ \t]*[0-9]+(?:[.．][0-9]+)?[A-Za-z]?[ \t]*"
        r"[(（][ \t]*(?:pp?\.?|第)[ \t]*[0-9]+[ \t]*页?[ \t]*[)）][ \t]*$",
        re.MULTILINE,
    )

    def heading(self, row: dict[str, Any]) -> ExerciseHeading | None:
        """The first exercise heading of ``row``, or ``None`` (an answer-key back-reference is none)."""
        content = self._content(row)
        for found in self._HEADING_LINE.finditer(content):
            built = self._build(found, True, (1, 2))
            if built is not None:
                return built
        lead = content[: self.LEAD_CHARS]
        for found in self._LEAD_MARK.finditer(lead):
            if found.group(0).startswith(("习题", "练习", "思考题")) and not self._lead_allowed(
                lead, found
            ):
                continue
            line_start = lead.rfind("\n", 0, found.start()) + 1
            line_end = content.find("\n", found.start())
            if self.ANSWER_KEY.match(
                content[line_start : line_end if line_end >= 0 else len(content)]
            ):
                continue
            built = self._build(found, False, (1, 2, 3, 4, 5, 6))
            if built is not None:
                return built
        return None

    def _next_row(self, row: dict[str, Any]) -> dict[str, Any] | None:
        found = self.connection.execute(
            f"SELECT {_ROW_COLUMNS} FROM chunks WHERE document_key = ? AND id > ? ORDER BY id LIMIT 1",
            (row["document_key"], row["chunk_id"]),
        ).fetchone()
        return chunk_row_from_db(found) if found is not None else None

    def _exercise_shaped(self, row: dict[str, Any], heading: ExerciseHeading) -> bool:
        tail = self._content(row)[heading.end : heading.end + self.SHAPE_CHARS]
        if self._ITEM_ONE.search("\n" + tail.lstrip(" \t")):
            return True
        if tail.strip():
            return False
        following = self._next_row(row)
        return following is not None and bool(
            self._ITEM_ONE.search("\n" + self._content(following)[: self.SHAPE_CHARS].lstrip())
        )

    def start(self, row: dict[str, Any]) -> ExerciseHeading | None:
        """The heading that starts a section at ``row``, or ``None``."""
        if not self._empty_section(row) or self._is_toc(row):
            return None
        heading = self.heading(row)
        if heading is None or not self._exercise_shaped(row, heading):
            return None
        return heading

    def is_start(self, row: dict[str, Any]) -> bool:
        return self.start(row) is not None

    def _short_line_stop(self, content: str) -> bool:
        for found in self._STOP_LINE.finditer(content):
            end = content.find("\n", found.start())
            line = content[found.start() : end if end >= 0 else len(content)]
            if len(line.strip()) <= self.STOP_LINE_CHARS:
                return True
        return False

    def _stops(self, row: dict[str, Any], chapter: int | None) -> bool:
        heading = self.heading(row)
        if heading is not None:
            return heading.chapter is not None and heading.chapter != chapter
        content = self._content(row)
        lead = content[: self.LEAD_CHARS]
        for found in [*self._ZH_CHAPTER.finditer(lead), *self._EN_CHAPTER.finditer(lead)]:
            if chapter is None or _to_int(found.group(1)) != chapter:
                return True
        first_line = content.lstrip().split("\n", 1)[0]
        if self._CAPS_TITLE.match(first_line):
            return True
        return bool(self._STOP_BLOCK.search(content)) or self._short_line_stop(content)

    def _following(self, start: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Rows after ``start`` in its document, read lazily (at most ``MAX_ROWS``)."""
        cursor = self.connection.execute(
            f"SELECT {_ROW_COLUMNS} FROM chunks WHERE document_key = ? AND id > ? ORDER BY id LIMIT ?",
            (start["document_key"], start["chunk_id"], self.MAX_ROWS),
        )
        try:
            for row in cursor:
                yield chunk_row_from_db(row)
        finally:
            cursor.close()

    def _new_page_without_items(self, row: dict[str, Any], previous: dict[str, Any]) -> bool:
        """A row opening a new page with no exercise item at all (a chapter-start page)."""
        page, before = row.get("page_index"), previous.get("page_index")
        if not isinstance(page, int) or not isinstance(before, int) or page == before:
            return False
        return not self._ITEM_ANY.search(self._content(row))

    def _section(self, start: dict[str, Any], chapter: int | None) -> list[dict[str, Any]]:
        rows = [start]
        first_page = start.get("page_index")
        for row in self._following(start):
            page = row.get("page_index")
            if not self._empty_section(row) or self._stops(row, chapter):
                break
            if self._new_page_without_items(row, rows[-1]):
                break
            if (
                isinstance(first_page, int)
                and isinstance(page, int)
                and page > first_page + self.MAX_PAGES
            ):
                break
            rows.append(row)
        return rows

    @staticmethod
    def _annotate(
        sections: list[tuple[ExerciseHeading, list[dict[str, Any]]]],
    ) -> list[dict[str, Any]]:
        """Chapter per section; only unnumbered heading-line sections count for the ordinal."""
        numbered = any(heading.chapter is not None for heading, _rows in sections)
        annotated: list[dict[str, Any]] = []
        ordinal = 0
        for heading, rows in sections:
            mapped = heading.chapter
            if mapped is None and heading.line:
                ordinal += 1
                mapped = None if numbered else ordinal
            for row in rows:
                annotated.append(
                    {**row, "exercise_chapter": mapped, "exercise_label": heading.label}
                )
        return annotated

    def sections(self, candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Annotated rows of every exercise section started among ``candidates`` (id order)."""
        covered: set[int] = set()
        by_document: dict[str, list[tuple[ExerciseHeading, list[dict[str, Any]]]]] = {}
        for row in sorted(candidates, key=lambda item: item["chunk_id"]):
            if row["chunk_id"] in covered:
                continue
            heading = self.start(row)
            if heading is None:
                continue
            rows = self._section(row, heading.chapter)
            covered.update(item["chunk_id"] for item in rows)
            by_document.setdefault(str(row.get("document_key") or ""), []).append((heading, rows))
        annotated = [item for sections in by_document.values() for item in self._annotate(sections)]
        return sorted(annotated, key=lambda item: item["chunk_id"])


class ExerciseHeaderLocator:
    """The exercise-section heading line of a row that has none of its own.

    A row gets a header only when it carries an exercise item, has no section start of its own,
    and lies inside an exercise section: walking back through its document (at most
    ``ExerciseSectionScanner.MAX_ROWS`` rows) the nearest section start is reached, and every row
    between that start and the row continues the section by the scanner's stop rules
    (``_stops``, new page without items, ``MAX_PAGES``) plus ``EXTRA_STOPS`` (bold or numbered
    section titles, bare ``Theorem 11.``, LADR ``2 B Title``). The start must be exercise-shaped
    (``ExerciseSectionScanner.start``) and its heading line-anchored (a line that begins with
    the header form; prose and per-item ``Exercise 5 Prove ...`` lines never are). A row from the
    exercise position lane (``from_position``) may also use a heading the scanner does not
    shape-check. The header is that line (at most ``HEADER_CHARS`` characters); a line without
    a chapter number takes the scanner's chapter ordinal as ``Chapter N `` or ``第N章 `` in front.
    ``""`` when there is no header.
    """

    HEADER_CHARS = 120
    _PREFIX = (
        rf"(?P<prefix>第[ \t]*{_NUM}[ \t]*[章节][ \t]*|(?i:chapter)[ \t]+[0-9]+[ \t]*[:：.\-]?[ \t]*"
        r"|§[ \t]*[0-9]+[ \t]*"
        r"|[0-9]+(?:\.[0-9]+)?[ \t]+)?"
    )
    # An optional page marker such as ``PAGE1`` ahead of the header form.
    _MARK = r"(?:[A-Za-z]+[0-9]+[ \t]+)?"
    _KEY = r"(?P<key>习题|练习|思考题|(?i:exercises?))"
    _LABEL = r"(?P<label>[ \t]*[0-9]+(?:[.．][ \t]*[0-9]+|[A-Za-z](?![A-Za-z]))?)?"
    # The whole line is the header form (an optional chapter prefix, the key, an optional label).
    _HEADER_LINE = re.compile(
        rf"^[ \t]*#*[ \t]*{_MARK}{_PREFIX}{_KEY}{_LABEL}[ \t]*[:：]?[ \t]*$", re.MULTILINE
    )
    # The line begins with the header form and goes on with more text.
    _HEADER_LEAD = re.compile(
        rf"^[ \t]*#*[ \t]*{_MARK}{_PREFIX}{_KEY}{_LABEL}(?=[ \t:：]).*$", re.MULTILINE
    )
    # Lines that end a section beyond the scanner's own stop rules.
    EXTRA_STOPS = re.compile(
        r"^[ \t]*\*\*[0-9]+(?:\.[0-9]+)*\.?[ \t]+[^*\n]{3,80}\*\*"
        r"|^[ \t]*#*[ \t]*[0-9]{1,2}\.[ \t]+[A-Z][A-Z ,'’:\-]{3,}[ \t]*$"
        r"|^[ \t]*#*[ \t]*(?:\*\*)?(?:Theorem|Definition|Lemma|Corollary|Proposition)[ \t]+[0-9]+\.(?:\*\*)?"
        r"|^[ \t]*#*[ \t]*[0-9]{1,2}[ \t]?[A-Z][ \t]+[A-Z][a-z]"
        r"|^[ \t]*#*[ \t]*\*{0,2}[0-9]+\.[0-9]+\.?\*{0,2}[ \t]+\*?[A-Z][^\n]{2,70}$"
        r"|^[ \t]*#*[ \t]*本章(?:数字资源|思维导图)",
        re.MULTILINE,
    )
    # An exercise item at the start of a line: ``1.`` ``*8.`` ``**1**`` ``2 Suppose`` (not an equation number ``(2)``).
    _LINE_ITEM = re.compile(
        r"^[ \t]*(?:[A-Za-z]+[0-9]+[ \t]+)?(?:\*{0,2}[0-9]{1,2}[.．、)）]\*{0,2}[ \t]+\S|\*\*[0-9]{1,2}\*\*|[0-9]{1,2}[ \t]+[A-Z(])",
        re.MULTILINE,
    )

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.scanner = ExerciseSectionScanner(connection)

    @staticmethod
    def _bare_item(found: re.Match[str]) -> bool:
        """A per-item line, not a section heading.

        English ``Exercise 5`` / ``Exercise 1.3: Title`` (singular key with a label) names one exercise; Chinese
        ``练习 2`` (plain number, no chapter prefix) likewise.
        """
        label = (found.group("label") or "").strip()
        key = found.group("key").lower()
        if key == "exercise":
            return bool(label)
        return key == "练习" and not found.group("prefix") and label.isdigit()

    def _heading_like(self, found: re.Match[str]) -> bool:
        """A dotted-label line is a heading with no sentence-final punctuation and a short (<= 60) or CJK title."""
        line = found.group(0).rstrip()
        title = line[found.end("label") :].strip()
        short_or_cjk = len(title) <= 60 or bool(re.search(r"[㐀-鿿]", title))
        return not re.search(r"[。．.?!？！]$", line) and short_or_cjk

    def _header_match(self, content: str) -> re.Match[str] | None:
        for found in self._HEADER_LINE.finditer(content):
            if not self._bare_item(found):
                return found
        for found in self._HEADER_LEAD.finditer(content):
            if found.group("key").lower() == "exercise" and (found.group("label") or "").strip():
                continue
            label = (found.group("label") or "").strip()
            dotted_or_lettered = bool(label) and not label.isdigit()
            if found.group("prefix") or dotted_or_lettered:
                return found
        return None

    def _line(self, start: dict[str, Any], heading: ExerciseHeading) -> str:
        content = str(start.get("content") or "")
        anchor = max(0, heading.end - 1)
        begin = content.rfind("\n", 0, anchor) + 1
        end = content.find("\n", anchor)
        line = content[begin : end if end >= 0 else len(content)].strip()
        return line[: self.HEADER_CHARS].rstrip()

    def _start(
        self, row: dict[str, Any], lenient: bool = False
    ) -> tuple[str, int | None, int, bool] | None:
        """``(header line, chapter, end offset in the row text, strong)`` of a section start heading in ``row`` (anchored; ``lenient`` adds the scanner's)."""
        scanner = self.scanner
        content = scanner._content(row)
        found = self._header_match(content)
        if found is not None:
            line = found.group(0).strip()[: self.HEADER_CHARS].rstrip()
            chapter = None
            for pattern in (scanner._ZH_CHAPTER, scanner._EN_CHAPTER):
                match = pattern.search(line)
                if match is not None:
                    chapter = _to_int(match.group(1))
                    break
            if chapter is None:
                number = re.search(r"[0-9]+", line)
                chapter = int(number.group(0)) if number else None
            # Strong: the line begins with a chapter-qualified form (第N章, Chapter N, §N); no shape check.
            qualified = re.match(
                r"(?:第|chapter|§)", (found.group("prefix") or "").strip(), re.IGNORECASE
            )
            dotted = bool(re.search(r"[.．]", found.group("label") or "")) and self._heading_like(
                found
            )
            strong = bool(qualified or dotted)
            return line, chapter, found.end(), strong
        if not lenient:
            return None
        heading = scanner.heading(row)
        if heading is None:
            return None
        return self._line(row, heading), heading.chapter, heading.end, False

    def _before(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        """Rows of the row's document at or before it, nearest first (at most ``MAX_ROWS`` + 1)."""
        cursor = self.connection.execute(
            f"SELECT {_ROW_COLUMNS} FROM chunks WHERE document_key = ? AND id <= ? ORDER BY id DESC LIMIT ?",
            (row["document_key"], row["chunk_id"], ExerciseSectionScanner.MAX_ROWS + 1),
        )
        try:
            return [chunk_row_from_db(found) for found in cursor]
        finally:
            cursor.close()

    def _continues(
        self, start: dict[str, Any], chapter: int | None, rows: list[dict[str, Any]]
    ) -> bool:
        """True when ``rows`` (after ``start``, in order) all continue the start's section."""
        scanner = self.scanner
        first_page = start.get("page_index")
        previous = start
        for item in rows:
            page = item.get("page_index")
            if not scanner._empty_section(item) or scanner._stops(item, chapter):
                return False
            if self.EXTRA_STOPS.search(scanner._content(item)):
                return False
            if scanner._new_page_without_items(item, previous):
                return False
            if (
                isinstance(first_page, int)
                and isinstance(page, int)
                and page > first_page + scanner.MAX_PAGES
            ):
                return False
            previous = item
        return True

    # A chapter-level heading line: ``Chapter 5 Title``, ``第三章 标题`` or ``1 THE REAL ... SYSTEMS``.
    _CHAPTER_HEAD = re.compile(
        rf"^[ \t]*#*[ \t]*(?:(?i:chapter)[ \t]+(?P<en>[0-9]{{1,2}})\b(?P<en_rest>[^\n]*)"
        rf"|第[ \t]*(?P<zh>{_NUM})[ \t]*章(?P<zh_rest>[^\n]*)"
        r"|(?P<num>[0-9]{1,2})[ \t]+[A-Z][A-Z ,'’:\-]{8,})[ \t]*$",
        re.MULTILINE,
    )
    CHAPTER_SCAN_ROWS = 1500
    # Chunks this close before a start may repeat its heading (overlapping text); not a previous section.
    OVERLAP_ROWS = 2

    def _chapter_in(self, content: str, end: int) -> int | None:
        """The printed chapter number of the last chapter-level heading line in ``content[:end]``."""
        found: int | None = None
        for match in self._CHAPTER_HEAD.finditer(content[:end]):
            line = match.group(0).strip()
            if match.group("num") is None:
                tail = match.group("en_rest") or match.group("zh_rest") or ""
                rest = tail.strip(" \t:：.-—")
                if re.search(r"[.\s…·][0-9]{1,4}$", line):
                    continue  # a table-of-contents line ends with its page number
                if tail and not tail[0].isspace() and tail[0] not in ":：.-—":
                    continue  # ``第6章数字资源`` / ``第3章开头问题...`` run on into prose
                if rest and not re.match(r"[A-Z一-鿿]", rest):
                    continue  # prose such as ``Chapter 3 shows that``
                if len(line) > 90 or re.search(r"[。，；,;]$", line):
                    continue
            elif content[: match.start()].strip():
                continue  # ``2 VALUES TAKEN ON ...`` inside a block is a section title; chapters open a block
            raw = match.group("en") or match.group("zh") or match.group("num")
            number = int(raw) if raw.isdigit() else _to_int(raw)
            if number is not None:
                found = number
        return found

    def _printed_chapter(self, start: dict[str, Any], header_line: str) -> int | None:
        """Printed chapter number of the section starting at ``start`` (never the scanner's ordinal).

        The nearest chapter-level heading before the header line, in the start row and the rows before it,
        and only while no earlier exercise section start lies in between; ``None`` when there is none.
        """
        scanner = self.scanner
        content = scanner._content(start)
        at = content.find(header_line)
        chapter = self._chapter_in(content, len(content) if at < 0 else at)
        if chapter is not None:
            return chapter
        cursor = self.connection.execute(
            f"SELECT {_ROW_COLUMNS} FROM chunks WHERE document_key = ? AND id < ? ORDER BY id DESC LIMIT ?",
            (start["document_key"], start["chunk_id"], self.CHAPTER_SCAN_ROWS),
        )
        try:
            for found in cursor:
                row = chunk_row_from_db(found)
                if scanner._is_toc(row):
                    continue
                text = scanner._content(row)
                near = int(start["chunk_id"]) - int(row["chunk_id"]) <= self.OVERLAP_ROWS
                if not near and self._header_match(text) is not None:
                    return (
                        None  # the previous exercise section: this section's chapter is not marked
                    )
                chapter = self._chapter_in(text, len(text))
                if chapter is not None:
                    return chapter
        finally:
            cursor.close()
        return None

    def _chapter_rows(self, start: dict[str, Any], *, after: bool) -> list[dict[str, Any]]:
        operator, order = (">", "ASC") if after else ("<", "DESC")
        cursor = self.connection.execute(
            f"SELECT {_ROW_COLUMNS} FROM chunks WHERE document_key = ? AND id {operator} ? "
            f"ORDER BY id {order} LIMIT ?",
            (start["document_key"], start["chunk_id"], self.CHAPTER_SCAN_ROWS),
        )
        try:
            return [chunk_row_from_db(found) for found in cursor]
        finally:
            cursor.close()

    def _bracketed_chapter(self, start: dict[str, Any], header_line: str) -> int | None:
        """Chapter N-1 for a section before the book's first chapter heading N.

        Only without ambiguity: no chapter heading and no other exercise section before the start
        (table-of-contents rows are skipped), and the first chapter-level heading after it, with no
        exercise section in between, is ``N >= 2``. Otherwise ``None`` (the bare header stays).
        """
        scanner = self.scanner
        content = scanner._content(start)
        at = content.find(header_line)
        if self._chapter_in(content, len(content) if at < 0 else at) is not None:
            return None
        for row in self._chapter_rows(start, after=False):
            if scanner._is_toc(row):
                continue
            text = scanner._content(row)
            near = int(start["chunk_id"]) - int(row["chunk_id"]) <= self.OVERLAP_ROWS
            if self._chapter_in(text, len(text)) is not None or (
                not near and self._header_match(text)
            ):
                return None
        tail = content[(at + len(header_line)) if at >= 0 else len(content) :]
        rows = [{"content": tail}, *self._chapter_rows(start, after=True)]
        for row in rows:
            text = scanner._content(row) if "chunk_id" in row else str(row["content"])
            if "chunk_id" in row and scanner._is_toc(row):
                continue
            chapter = self._first_chapter_in(text)
            if chapter is not None:
                return chapter - 1 if chapter >= 2 else None
            if "chunk_id" in row and self._header_match(text) is not None:
                return None  # another exercise section first: ambiguous
        return None

    def _first_chapter_in(self, content: str) -> int | None:
        for end in sorted({match.end() for match in self._CHAPTER_HEAD.finditer(content)}):
            found = self._chapter_in(content, end)
            if found is not None:
                return found
        return None

    def _labelled(self, line: str, start: dict[str, Any]) -> str:
        """The header line with its printed chapter in front when the line carries no number.

        Without a printed chapter, an unambiguous bracketing chapter is used.
        """
        if re.search(r"[0-9]", line) or self.scanner._ZH_CHAPTER.search(line):
            return line
        chapter = self._printed_chapter(start, line)
        if chapter is None:
            chapter = self._bracketed_chapter(start, line)
        if chapter is None:
            return line
        latin = not re.search(r"[㐀-鿿]", line)
        label = f"Chapter {chapter} " if latin else f"第{chapter}章 "
        return (label + line)[: self.HEADER_CHARS].rstrip()

    def header(self, row: dict[str, Any], from_position: bool = False) -> str:
        scanner = self.scanner
        chunk_id = row.get("chunk_id")
        if (
            isinstance(chunk_id, bool)
            or not isinstance(chunk_id, int)
            or not row.get("document_key")
        ):
            return ""
        content = scanner._content(row)
        has_item = (
            scanner._ITEM_ANY.search(content) if from_position else self._LINE_ITEM.search(content)
        )
        if self._start(row, lenient=True) is not None or not has_item:
            return ""
        nearest_first = self._before(row)
        for index, candidate in enumerate(nearest_first):
            if index == 0 or not scanner._empty_section(candidate) or scanner._is_toc(candidate):
                continue
            if scanner.ANSWER_KEY.search(scanner._content(candidate)):
                return ""  # Rows after an answer-key marker are answers, not exercises
            found = self._start(candidate, lenient=from_position)
            if found is None:
                continue
            line, chapter, end, strong = found
            shaped = strong or scanner._exercise_shaped(
                candidate, ExerciseHeading(True, chapter, None, end)
            )
            if not from_position and not shaped:
                # Not an exercise-shaped start: an ordinary mention, keep looking further back.
                continue
            between = list(reversed(nearest_first[:index]))
            # The row's own text counts only up to its first exercise item: a section title after the
            # exercises (the next subsection starting in the same block) does not cancel them.
            first = self._LINE_ITEM.search(content)
            if first is not None and between:
                line_end = content.find("\n", first.start())
                kept = content if line_end < 0 else content[:line_end]
                between[-1] = {**between[-1], "content": kept}
            if not self._continues(candidate, chapter, between):
                return ""
            return self._labelled(line, candidate)
        return ""


def load_exercise_rows(
    db_path: Path,
    *,
    document_keys: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Read rows whose section or opening text carries an exercise marker.

    Returned passages keep their public service identifiers and carry a zero score.
    Rows of an
    exercise section in a book without section labels (``ExerciseSectionScanner``)
    are added, and every row of such a section carries ``exercise_chapter`` and
    ``exercise_label``.
    """
    if document_keys is not None and not document_keys:
        return []
    from deeptutor.services.rag.library_search_readers import (
        read_document_passages,
        read_documents,
    )

    def read_rows() -> list[dict[str, Any]]:
        keys = list(document_keys) if document_keys is not None else read_documents(db_path)
        rows: list[dict[str, Any]] = []
        for document_key in keys:
            rows.extend(read_document_passages(db_path, str(document_key)))
        return rows

    all_rows = read_rows()
    # ``chunk_id`` and ``row_id`` are public service identities and may be opaque.
    # The scanner needs a numeric cursor only for its in-memory SQLite adapter;
    # ``ordinal`` is the service's document-local ordering field.
    cursor_rows = [
        {
            **row,
            "chunk_id": int(row["ordinal"]),
            "row_id": int(row["ordinal"]),
        }
        for row in all_rows
    ]
    candidates = [
        row
        for row in cursor_rows
        if any(
            marker in str(row.get("section") or "").casefold()
            for marker in ("习题", "练习", "exercise")
        )
        or any(
            marker in str(row.get("content") or "")[:160].casefold()
            for marker in ("习题", "练习", "exercise")
        )
    ]
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE chunks (id INTEGER, file_name TEXT, document_key TEXT, source_digest TEXT, "
        "page INTEGER, page_label TEXT, page_index INTEGER, section TEXT, locator_kind TEXT, "
        "content TEXT, block_ids TEXT, page_source TEXT, alignment_score REAL, "
        "alignment_method TEXT, reference_text TEXT)"
    )
    for row in cursor_rows:
        connection.execute(
            "INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                row["row_id"],
                row["file_name"],
                row["document_key"],
                row["source_digest"],
                row["page"],
                row["page_label"],
                row["page_index"],
                row["section"],
                row["locator_kind"],
                row["content"],
                json.dumps(row["block_ids"]),
                row["page_source"],
                row["alignment_score"],
                row["alignment_method"],
                row["reference_text"],
            ),
        )
    sections = ExerciseSectionScanner(connection).sections(candidates)
    connection.close()
    by_ordinal = {(str(row["document_key"]), int(row["ordinal"])): row for row in all_rows}
    selected = {
        str(row["chunk_id"]): by_ordinal[(str(row["document_key"]), int(row["ordinal"]))]
        for row in candidates
    }
    for section in sections:
        original = by_ordinal[(str(section["document_key"]), int(section["chunk_id"]))]
        selected[str(original["chunk_id"])] = {
            **original,
            "exercise_chapter": section.get("exercise_chapter"),
            "exercise_label": section.get("exercise_label"),
        }
    return sorted(
        selected.values(),
        key=lambda row: (str(row["document_key"]), int(row["ordinal"])),
    )


def attach_exercise_headers(
    all_rows: Sequence[dict[str, Any]], selected: Sequence[dict[str, Any]]
) -> None:
    """Attach section headers using rows already read through the service."""
    if not all_rows or not selected:
        return
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE chunks (id INTEGER, file_name TEXT, document_key TEXT, source_digest TEXT, "
        "page INTEGER, page_label TEXT, page_index INTEGER, section TEXT, locator_kind TEXT, "
        "content TEXT, block_ids TEXT, page_source TEXT, alignment_score REAL, "
        "alignment_method TEXT, reference_text TEXT)"
    )

    def cursor_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row,
            "chunk_id": int(row["ordinal"]),
            "row_id": int(row["ordinal"]),
        }

    cursor_rows = [cursor_row(row) for row in all_rows]
    for row in cursor_rows:
        connection.execute(
            "INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                row["row_id"],
                row["file_name"],
                row["document_key"],
                row["source_digest"],
                row["page"],
                row["page_label"],
                row["page_index"],
                row["section"],
                row["locator_kind"],
                row["content"],
                json.dumps(row["block_ids"]),
                row["page_source"],
                row["alignment_score"],
                row["alignment_method"],
                row["reference_text"],
            ),
        )
    locator = ExerciseHeaderLocator(connection)
    try:
        for candidate in selected:
            if candidate.get("window_of"):
                members = [
                    {
                        **member,
                        "chunk_id": int(member["ordinal"]),
                        "row_id": int(member["ordinal"]),
                        "document_key": member.get("document_key") or candidate.get("document_key"),
                    }
                    for member in candidate.get("_window_members") or []
                ]
                header = next(
                    (found for found in (locator.header(member) for member in members) if found),
                    "",
                )
            else:
                header = locator.header(
                    cursor_row(candidate),
                    from_position=candidate.get("_position_method") is not None,
                )
            if header:
                candidate["exercise_section_header"] = header
    finally:
        connection.close()


def chunk_row_from_db(row: Sequence[Any]) -> dict[str, Any]:
    """One ``_ROW_COLUMNS`` tuple as a zero-score ``search_database``-shaped row."""
    try:
        block_ids = json.loads(row[10])
    except (TypeError, ValueError, json.JSONDecodeError):
        block_ids = []
    if not isinstance(block_ids, list):
        block_ids = []
    return {
        "chunk_id": int(row[0]),
        "file_name": row[1],
        "document_key": row[2],
        "source_digest": row[3],
        "page": row[4],
        "page_label": row[5],
        "page_index": row[6],
        "section": row[7],
        "locator_kind": row[8],
        "content": row[9],
        "block_ids": [str(value) for value in block_ids],
        "page_source": row[11],
        "alignment_score": row[12],
        "alignment_method": row[13],
        "reference_text": row[14],
        "snippet": "",
        "score": 0.0,
    }


__all__ = [
    "ChapterMapper",
    "ExerciseHeading",
    "ExerciseHeaderLocator",
    "ExerciseSectionScanner",
    "attach_exercise_headers",
    "chunk_row_from_db",
    "PositionMatcher",
    "PositionParser",
    "PositionRef",
    "load_exercise_rows",
    "parse_position",
    "position_candidates",
    "position_matches",
]
