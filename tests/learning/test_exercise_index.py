"""Chapter-located exercise extraction - candidates, rule loop, regex-only execution, self-check, cache.

Synthetic OCR pages and a scripted rule writer / fake JEV only. No network, no model, no real book text.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from deeptutor.learning.exercise_index import (
    AnswerRegion,
    BookSection,
    BookText,
    CandidateFinder,
    ChapterLayout,
    ChapterNumber,
    ExerciseIndexBuilder,
    ExerciseIndexJobs,
    ExtractionEvaluation,
    ExtractionPipeline,
    IndexTarget,
    MarkdownBook,
    PageTextAssembler,
    RuleAuthor,
    RuleExecutionError,
    RuleRunner,
    RuleSpec,
    RuleSpecError,
    SafePattern,
    SampleLocator,
)
from deeptutor.learning.qbank.store import QuestionBankStore


class ScriptedWriter:
    def __init__(self, replies: list[dict]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, str]]] = []

    async def reply(self, messages):
        self.seen.append(list(messages))
        if not self.replies:
            raise RuntimeError("no scripted reply left")
        return json.dumps(self.replies.pop(0), ensure_ascii=False)


#: A synthetic book whose exercise block is headed by a coined name, 「虚构练兵场」 (no 「习题」 anywhere).
QUESTION_PAGES = {
    0: "# 第1章 SYNTH甲章\nSYNTH 正文第一段。\n1. 这是正文里的编号列表\n2. 也不是习题",
    1: "SYNTH 正文第二段。\n虚构练兵场\n1. SYNTH-P1-1 求 SYNTH 甲量？\n2. SYNTH-P1-2 说明 SYNTH 过程。\n（1）SYNTH 小问\n3. SYNTH-P1-3 计算 SYNTH 乙量？",
    2: "# 第2章 SYNTH乙章\nSYNTH 正文。",
    3: "虚构练兵场\n1. SYNTH-P2-1 求 SYNTH 丙量？\n2. SYNTH-P2-2 写出 SYNTH 序列？",
    4: "# 第3章 SYNTH附录\nSYNTH 说明文字，没有习题。",
}
ANSWER_PAGES = {
    0: "# 第1章\n1. SYNTH-A1-1\n2. SYNTH-A1-2\n3. SYNTH-A1-3",
    1: "# 第2章\n1. SYNTH-A2-1\n2. SYNTH-A2-2",
}
RULES = {
    "block_mode": "heading",
    "block_start": ["^虚构练兵场"],
    "problem_number": r"^(\d{1,3})\.",
    "sub_question": r"^[（(]\d[)）]",
    "answer_number": r"^(\d{1,3})\.",
}


def _book(pages=QUESTION_PAGES, key="questions") -> BookText:
    return MarkdownBook.load(pages, document_key=key)


def _inputs(pages=QUESTION_PAGES, answers=ANSWER_PAGES):
    book = _book(pages)
    region = (
        AnswerRegion(book=_book(answers, "answers"))
        if answers is not None
        else AnswerRegion(book=None)
    )
    return ExtractionPipeline(None).inputs(book, region)


def _run(rules=RULES, pages=QUESTION_PAGES, answers=ANSWER_PAGES):
    inputs = _inputs(pages, answers)
    spec = RuleSpec.parse(rules, needs_answers=inputs.needs_answers)
    runs = RuleRunner().run(
        spec, book=inputs.book, chapters=inputs.chapters, answers=inputs.answers
    )
    from deeptutor.learning.exercise_index import IndexAudit

    IndexAudit().check(runs, needs_answers=inputs.needs_answers)
    return runs


class TestBookShape:
    def test_markdown_headings_make_the_chapter_tree_and_units(self):
        book = _book()
        chapters = ChapterLayout().chapters(book)
        assert [(c.key, c.start_page, c.end_page, c.number) for c in chapters] == [
            ("1", 0, 1, 1),
            ("2", 2, 3, 2),
            ("3", 4, 4, 3),
        ]

    def test_markdown_pages_load_from_a_directory_and_page_markers(self, tmp_path: Path):
        folder = tmp_path / "pages"
        folder.mkdir()
        (folder / "page_0002.md").write_text("# 第1章 SYNTH\n1. a", encoding="utf-8")
        (folder / "page_0003.md").write_text("2. b", encoding="utf-8")
        assert sorted(MarkdownBook.load(folder).pages) == [2, 3]
        single = tmp_path / "book.md"
        single.write_text("<!-- page 7 -->\n# 第1章\n<!-- page 8 -->\n1. x", encoding="utf-8")
        assert sorted(MarkdownBook.load(single).pages) == [7, 8]

    def test_index_chunks_are_rejoined_across_their_overlap(self):
        lines = PageTextAssembler.lines(
            5,
            [
                ("11", "第一行文字内容\n第二行开头部分内容"),
                ("12", "第二行开头部分内容继续\n第三行"),
            ],
        )
        assert [line.text for line in lines] == [
            "第一行文字内容",
            "第二行开头部分内容继续",
            "第三行",
        ]
        assert [line.chunk_id for line in lines] == ["11", "11", "12"]

    @pytest.mark.parametrize(
        ("title", "number"),
        [
            ("第3章 力", 3),
            ("第十二章 波", 12),
            ("Chapter 4 Heat", 4),
            ("5 Waves", 5),
            ("附录", None),
        ],
    )
    def test_chapter_numbers(self, title, number):
        assert ChapterNumber.of(title) == number


class TestCandidates:
    def test_a_recurring_chapter_end_heading_is_found_without_a_keyword_list(self):
        inputs = _inputs()
        assert "虚构练兵场" in inputs.candidates.recurring
        signals = {page.page_index: page.signals for page in inputs.candidates.pages}
        assert "recurring" in signals[1] and "recurring" in signals[3]
        assert "keyword" not in signals[1]

    def test_the_keyword_list_is_only_a_signal(self):
        pages = {
            0: "# 第1章\n正文",
            1: "思考题\n1. SYNTH a？\n2. SYNTH b？",
            2: "# 第2章\n正文",
            3: "思考题\n1. SYNTH c？",
        }
        candidates = CandidateFinder().find(_book(pages), ChapterLayout().chapters(_book(pages)))
        signals = {page.page_index: page.signals for page in candidates.pages}
        assert "keyword" in signals[1] and "recurring" in signals[1]

    def test_samples_are_two_chapters_best_pages_and_their_answer_pages(self):
        inputs = _inputs()
        sample = SampleLocator().locate(
            inputs.chapters, inputs.candidates, inputs.answers, inputs.book
        )
        assert [chapter.key for chapter in sample.chapters] == ["1", "2"]
        assert 1 in sample.question_pages and 3 in sample.question_pages
        assert sample.answer_pages == (0, 1)


class TestRuleExecution:
    def test_problems_numbers_pages_chunks_and_answers(self):
        runs = _run()
        first, second, third = runs
        assert [p.number for p in first.problems] == ["1", "2", "3"]
        assert first.problems[1].sub_questions == 1
        assert first.problems[0].page_start == 1 and first.problems[0].chunk_ids == ["p1"]
        assert "SYNTH 小问" in first.problems[1].stem
        assert [p.answer for p in first.problems] == ["SYNTH-A1-1", "SYNTH-A1-2", "SYNTH-A1-3"]
        assert [p.answer for p in second.problems] == ["SYNTH-A2-1", "SYNTH-A2-2"]
        assert (first.status, second.status, third.status) == ("ok", "ok", "no_exercises")

    def test_answer_labels_are_removed_before_storing_answers(self):
        runs = _run(
            answers={
                0: "# 第1章\n1. 参考答案：SYNTH-A1-1\n2. 解答：SYNTH-A1-2\n3. 答：SYNTH-A1-3",
                1: "# 第2章\n1. 解析：SYNTH-A2-1\n2. SYNTH-A2-2",
            }
        )
        assert [p.answer for p in runs[0].problems] == [
            "SYNTH-A1-1",
            "SYNTH-A1-2",
            "SYNTH-A1-3",
        ]
        assert [p.answer for p in runs[1].problems] == ["SYNTH-A2-1", "SYNTH-A2-2"]

    def test_numbered_prose_outside_the_block_is_not_a_problem(self):
        assert not any("正文里的编号列表" in p.stem for p in _run()[0].problems)

    def test_chapter_end_mode_needs_no_heading(self):
        pages = {
            0: "# 第1章\n正文",
            1: "1. SYNTH-X 一？\n2. SYNTH-Y 二？",
            2: "# 第2章\n正文",
            3: "1. SYNTH-Z 三？",
        }
        rules = {"block_mode": "chapter_end", "problem_number": r"^(\d+)\."}
        runs = _run(rules, pages, None)
        assert [len(run.problems) for run in runs] == [2, 1]
        assert all(run.status == "ok" for run in runs)

    def test_whole_chapter_mode_skips_marked_paragraphs(self):
        pages = {
            0: "# 第1章 SYNTH练习册\n知识要点\n1. 这是要点不是题\n基础训练\n1. SYNTH-W1？\n2. SYNTH-W2？",
            1: "# 第2章 SYNTH练习册\n基础训练\n1. SYNTH-W3？",
        }
        rules = {
            "block_mode": "whole_chapter",
            "skip_headings": ["^知识要点"],
            "resume_headings": ["^基础训练"],
            "problem_number": r"^(\d+)\.",
        }
        runs = _run(rules, pages, None)
        assert [[p.stem for p in run.problems] for run in runs] == [
            ["1. SYNTH-W1？", "2. SYNTH-W2？"],
            ["1. SYNTH-W3？"],
        ]

    def test_registered_answer_pages_are_never_exercise_pages(self):
        chapters = ChapterLayout().chapters(_book(), skip=[(1, 1)])
        assert chapters[0].spans == ((0, 0),)

    def test_answers_in_the_same_book_never_reuse_problem_lines(self):
        pages = {
            0: "# 第1章\n虚构练兵场\n1. SYNTH-Q1\n2. SYNTH-Q2",
            1: "# 第2章\n正文",
            2: "答案\n第1章\n1. SYNTH-R1\n2. SYNTH-R2",
        }
        book = _book(pages)
        rules = {**RULES, "answer_chapter_heading": r"^第(\d+)章"}
        spec = RuleSpec.parse(rules, needs_answers=True)
        runs = RuleRunner().run(
            spec,
            book=book,
            chapters=ChapterLayout().chapters(book),
            answers=AnswerRegion(book=book),
        )
        assert [p.answer for p in runs[0].problems] == ["SYNTH-R1", "SYNTH-R2"]

    @pytest.mark.parametrize(
        ("stem", "solved"),
        [
            ("1. 证明：对任意正整数 n，SYNTH 成立。", False),
            ("1. 求证：SYNTH 成立。", False),
            ("1. 求 x 的值。\n证明：由 SYNTH 得。", True),
            ("1. 求 x 的值。\n解：x=1", True),
            ("1. 证明：SYNTH 成立。\n证明：由归纳法。", True),
        ],
    )
    def test_a_proof_prompt_is_the_task_and_a_later_opener_is_a_solution(self, stem, solved):
        pages = {0: f"# 第1章\n虚构练兵场\n{stem}", 1: "# 第2章\n正文"}
        problem = _run(pages=pages, answers=None)[0].problems[0]
        assert problem.contains_answer is solved

    def test_a_stem_holding_its_own_solution_is_not_posable(self):
        pages = {0: "# 第1章\n虚构练兵场\n1. SYNTH 求 x。\n解：x=1", 1: "# 第2章\n正文"}
        problem = _run(pages=pages, answers=None)[0].problems[0]
        assert problem.contains_answer and not problem.posable


class TestSelfCheck:
    def test_a_numbering_gap_flags_the_problem_and_the_lost_markers_neighbour(self):
        # The OCR dropped "2.": its text now sits in problem 1's statement, so problem 1 is unverified too.
        pages = dict(QUESTION_PAGES)
        pages[3] = "虚构练兵场\n1. SYNTH a？\n3. SYNTH c？\n4. SYNTH d？"
        run = _run(pages=pages, answers=None)[1]
        assert run.status == "ok"
        assert [p.needs_review for p in run.problems] == [True, True, False]
        assert [p.posable for p in run.problems] == [False, False, True]
        assert run.issues[0]["issue"] == "numbering_gap" and run.issues[0]["expected"] == "2"

    def test_zero_problems_where_the_block_heading_is_present_needs_review(self):
        runs = _run({**RULES, "problem_number": r"^Problem (\d+)"}, answers=None)
        assert runs[0].status == "needs_review"
        assert runs[0].issues[0]["issue"] == "zero_problems"
        assert runs[2].status == "no_exercises"

    def test_answer_mismatch_needs_review(self):
        answers = {0: "# 第1章\n1. SYNTH-A1-1", 1: "# 第2章\n1. SYNTH-A2-1\n2. SYNTH-A2-2"}
        runs = _run(answers=answers)
        assert runs[0].status == "needs_review"
        assert runs[0].issues[0]["issue"] == "answer_mismatch"
        assert runs[1].status == "ok"

    def test_a_dense_page_counts_as_exercises_for_the_zero_check(self):
        pages = {0: "# 第1章\n1. a？\n2. b？\n3. c？\n4. d？", 1: "# 第2章\n正文"}
        runs = _run(
            {"block_mode": "heading", "block_start": ["^NOPE"], "problem_number": r"^(\d+)\."},
            pages,
            None,
        )
        assert runs[0].status == "needs_review" and runs[1].status == "no_exercises"


class TestChapterUnits:
    """Which tree level is a book's chapters: not its parts, not its hundreds of subsections."""

    @staticmethod
    def _units(sections, last):
        pages = {index: "SYNTH" for index in range(last + 1)}
        book = MarkdownBook.load(pages, sections=sections)
        return ChapterLayout().chapters(book)

    def test_chapters_beat_a_part_level_above_them(self):
        parts = [BookSection("第一篇 SYNTH", 0, 99, 1), BookSection("第二篇 SYNTH", 100, 199, 1)]
        chapters = [BookSection(f"第{n}章 SYNTH", (n - 1) * 25, n * 25 - 1, 2) for n in range(1, 9)]
        units = self._units(parts + chapters, 199)
        assert [unit.number for unit in units] == list(range(1, 9))

    def test_chapters_beat_hundreds_of_subsections(self):
        chapters = [
            BookSection(f"Chapter {n} SYNTH", (n - 1) * 40, n * 40 - 1, 1) for n in range(1, 6)
        ]
        subsections = [BookSection(f"{n // 40 + 1}.{n % 40} SYNTH", n, n, 2) for n in range(200)]
        units = self._units(chapters + subsections, 199)
        assert len(units) == 5 and units[0].label == "1"

    def test_a_numbered_chapter_run_is_found_across_unreliable_levels(self):
        # A flat OCR heading tree: chapters and sections all at level 1, chapters only told apart by 「第N章」.
        sections = []
        for n in range(1, 7):
            start = (n - 1) * 30
            sections.append(BookSection(f"第{n}章 SYNTH", start, start + 29, 1))
            sections.extend(
                BookSection(f"{n}.{m} SYNTH", start + m * 6, start + m * 6 + 5, 1)
                for m in range(1, 5)
            )
        units = self._units(sections, 179)
        assert [unit.number for unit in units] == list(range(1, 7))
        # Section-level exercise pages stay inside their chapter unit.
        assert units[0].start_page == 0 and units[0].end_page == 29

    def test_two_huge_units_lose_to_a_chapter_level(self):
        halves = [BookSection("上册", 0, 149, 1), BookSection("下册", 150, 299, 1)]
        chapters = [BookSection(f"{n} SYNTH", (n - 1) * 30, n * 30 - 1, 2) for n in range(1, 11)]
        assert len(self._units(halves + chapters, 299)) == 10

    def test_chapters_lost_by_ocr_are_recovered_where_the_section_numbering_restarts(self):
        sections = [
            BookSection("第一章 SYNTH", 0, 0, 2),
            BookSection("第二章 SYNTH", 0, 0, 2),
        ]  # contents page
        sections += [BookSection(f"第{m}节 SYNTH", 0, 0, 2) for m in "一二三"]
        page = 5
        for _chapter in range(4):
            for m in "一二三":
                sections.append(BookSection(f"第{m}节 SYNTH", page, page + 9, 2))
                page += 10
        units = self._units(sections, page)
        assert [unit.start_page for unit in units] == [0, 5, 35, 65, 95]
        assert units[0].title == "前言"

    def test_section_designators_imply_their_chapters(self):
        sections = [
            BookSection(f"{n}.{m} SYNTH", (n - 1) * 30 + m * 7, (n - 1) * 30 + m * 7 + 6, 2)
            for n in range(1, 5)
            for m in range(4)
        ]
        units = self._units(sections, 119)
        assert [unit.number for unit in units] == [1, 2, 3, 4]

    def test_labels_keep_letter_suffixes(self):
        assert ChapterNumber.label("2A SYNTH") == "2A"
        assert ChapterNumber.label("第三章 SYNTH") == "3"
        assert ChapterNumber.label("Chapter 4 SYNTH") == "4"
        assert ChapterNumber.label("3.2 SYNTH") is None


class TestNumberingBlocks:
    def test_groups_that_restart_at_one_are_separate_blocks(self):
        pages = {
            0: "# 第1章 SYNTH\n习题 1.1\n1. SYNTH a\n2. SYNTH b\n习题 1.2\n1. SYNTH c\n2. SYNTH d\n3. SYNTH e",
            1: "# 第2章 SYNTH\n正文",
        }
        rules = {"block_mode": "heading", "block_start": [r"^习题"], "problem_number": r"^(\d+)\."}
        run = _run(rules, pages, None)[0]
        assert run.status == "ok"
        assert [p.block for p in run.problems] == [1, 1, 2, 2, 2]

    def test_an_unconfirmed_restart_is_a_new_block_but_needs_a_check(self):
        pages = {0: "# 第1章\n1. SYNTH a\n2. SYNTH b\n1. SYNTH c\n2. SYNTH d", 1: "# 第2章\n正文"}
        run = _run({"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, pages, None)[0]
        assert [p.block for p in run.problems] == [1, 1, 2, 2]
        assert run.status == "needs_review" and run.issues[0]["issue"] == "unconfirmed_restart"

    def test_a_restart_on_a_tree_node_page_is_confirmed(self):
        pages = {
            0: "# 第1章\n1. SYNTH a\n2. SYNTH b",
            1: "## 1.2 SYNTH\n1. SYNTH c\n2. SYNTH d",
            2: "# 第2章\n正文",
        }
        run = _run({"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, pages, None)[0]
        assert run.status == "ok" and [p.block for p in run.problems] == [1, 1, 2, 2]

    def test_a_restart_is_confirmed_by_aligned_answers(self):
        pages = {0: "# 第1章\n1. SYNTH a\n2. SYNTH b\n1. SYNTH c", 1: "# 第2章\n正文"}
        answers = {0: "# 第1章\n1. SYNTH-R1\n2. SYNTH-R2\n1. SYNTH-R3"}
        rules = {
            "block_mode": "whole_chapter",
            "problem_number": r"^(\d+)\.",
            "answer_number": r"^(\d+)\.",
        }
        run = _run(rules, pages, answers)[0]
        assert run.status == "ok"
        assert [p.answer for p in run.problems] == ["SYNTH-R1", "SYNTH-R2", "SYNTH-R3"]

    def test_a_gap_or_duplicate_inside_a_block_still_flags(self):
        pages = {0: "# 第1章\n1. SYNTH a\n2. SYNTH b\n2. SYNTH c\n4. SYNTH d", 1: "# 第2章\n正文"}
        run = _run({"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, pages, None)[0]
        assert run.status == "ok"
        assert [p.needs_review for p in run.problems] == [False, True, True, True]
        assert [issue["issue"] for issue in run.issues] == ["duplicate_number", "numbering_gap"]

    def test_compound_numbers_compare_the_whole_key(self):
        pages = {
            0: "# 第2章\n虚构想一想\n2-1 SYNTH a？\n2-2 SYNTH b？\n2-3 SYNTH c？",
            1: "# 第3章\n虚构想一想\n3-1 SYNTH d？\n3-3 SYNTH e？\n3-4 SYNTH f？",
        }
        rules = {
            "block_mode": "heading",
            "block_start": [r"^虚构想一想"],
            "problem_number": r"^(\d+-\d+)\s",
        }
        first, second = _run(rules, pages, None)
        assert first.status == "ok"
        assert second.status == "ok"
        # The lost "3-2" left its text in 3-1's statement: the neighbour is flagged with 3-3.
        assert [p.needs_review for p in second.problems] == [True, True, False]
        assert second.issues[0] == {
            "issue": "numbering_gap",
            "number": "3-3",
            "page": 2,
            "expected": "3-2",
        }


class TestCompoundBlocks:
    """Blocks under a heading of the book's own, problems numbered 「章-题」 that restart per chapter."""

    PAGES = {
        0: "# 第2章 SYNTH\n正文。\n虚构想一想\n2-1 SYNTH 一？\n2-2 SYNTH 二？\n2-3 SYNTH 三？",
        1: "# 第3章 SYNTH\n正文。\n虚构想一想\n3-1 SYNTH 四？\n3-2 SYNTH 五？",
    }

    @pytest.mark.parametrize("pattern", [r"^(\d+-\d+)\s", r"^(\d+)-\d+\s", r"^\d+-(\d+)\s"])
    def test_a_block_starting_at_n_1_is_clean_whichever_side_the_pattern_captured(self, pattern):
        rules = {
            "block_mode": "heading",
            "block_start": [r"^虚构想一想"],
            "problem_number": pattern,
        }
        first, second = _run(rules, self.PAGES, None)
        assert [p.number for p in first.problems] == ["2-1", "2-2", "2-3"]
        assert [p.number for p in second.problems] == ["3-1", "3-2"]
        assert first.status == second.status == "ok" and not first.issues and not second.issues

    def test_a_repeated_compound_number_is_still_a_duplicate(self):
        pages = {0: "# 第2章\n虚构想一想\n2-1 SYNTH a？\n2-1 SYNTH b？", 1: "# 第3章\n正文"}
        rules = {
            "block_mode": "heading",
            "block_start": [r"^虚构想一想"],
            "problem_number": r"^(\d+-\d+)\s",
        }
        run = _run(rules, pages, None)[0]
        assert [issue["issue"] for issue in run.issues] == ["duplicate_number"]


class TestNoSignalNoExercises:
    def test_numbered_prose_the_problem_pattern_rejects_is_no_exercise_signal(self):
        listing = "\n".join(f"{n}. SYNTH 结构 {n}" for n in range(1, 9))
        pages = {
            0: f"# 第1章 SYNTH\n{listing}",
            1: "# 第2章 SYNTH\n虚构想一想\n2-1 SYNTH？\n2-2 SYNTH？",
        }
        rules = {
            "block_mode": "heading",
            "block_start": [r"^虚构想一想"],
            "problem_number": r"^(\d+-\d+)\s",
        }
        first, second = _run(rules, pages, None)
        assert first.status == "no_exercises" and first.issues == []
        assert second.status == "ok"


class TestSharedPageBoundary:
    def test_a_block_ending_on_the_next_units_first_page_stays_with_its_unit(self):
        pages = {
            0: "# 第1章 SYNTH\n正文\n习题\n1. SYNTH-A？\n2. SYNTH-B？",
            1: "3. SYNTH-C？\n4. SYNTH-D？\n# 第2章 SYNTH\n正文\n习题\n1. SYNTH-E？",
        }
        rules = {"block_mode": "heading", "block_start": [r"^习题"], "problem_number": r"^(\d+)\."}
        first, second = _run(rules, pages, None)
        assert [p.number for p in first.problems] == ["1", "2", "3", "4"]
        assert first.problems[2].page_start == 1
        assert [p.number for p in second.problems] == ["1"]
        assert first.status == second.status == "ok"

    def test_the_unit_starts_at_its_heading_line(self):
        pages = {0: "# 第1章 SYNTH\n正文", 1: "SYNTH 上一章的尾巴\n# 第2章 SYNTH\n正文"}
        chapters = ChapterLayout().chapters(_book(pages))
        assert (chapters[0].spill_lines, chapters[1].start_line) == (1, 1)
        assert [line.text for line in chapters[1].lines(_book(pages))] == ["# 第2章 SYNTH", "正文"]


class TestAnswerAlignment:
    """A wrong answer key is worse than none: answers pair with problem groups or not at all."""

    BOOK = {
        0: "# 第1章 SYNTH\n习题 1.1\n1. SYNTH a\n2. SYNTH b\n习题 1.2\n1. SYNTH c\n2. SYNTH d\n习题 1.3\n1. SYNTH e\n2. SYNTH f",
        1: "# 第2章 SYNTH\n正文",
    }
    RULES = {
        "block_mode": "heading",
        "block_start": [r"^习题"],
        "problem_number": r"^(\d+)\.",
        "answer_number": r"^(\d+)\.",
    }

    def test_a_missing_middle_group_leaves_the_chapter_unanswered_and_in_review(self):
        answers = {0: "# 第1章\n1. SYNTH-R1\n2. SYNTH-R2\n1. SYNTH-R5\n2. SYNTH-R6"}
        run = _run(self.RULES, self.BOOK, answers)[0]
        assert all(not p.answer for p in run.problems)
        assert run.status == "needs_review"
        assert run.issues[-1] == {
            "issue": "answer_alignment",
            "reason": "answer_groups_do_not_match_problem_blocks",
        }

    def test_labelled_answer_groups_pair_with_the_block_of_the_same_label(self):
        answers = {0: "1.1\n1. SYNTH-R1\n2. SYNTH-R2\n1.3\n1. SYNTH-R5\n2. SYNTH-R6"}
        rules = {**self.RULES, "answer_chapter_heading": r"^(\d+\.\d+)$"}
        run = _run(rules, self.BOOK, answers)[0]
        assert [p.answer for p in run.problems] == [
            "SYNTH-R1",
            "SYNTH-R2",
            "",
            "",
            "SYNTH-R5",
            "SYNTH-R6",
        ]
        # Not misaligned, only incomplete: the plain match-rate rule decides.
        assert [issue["issue"] for issue in run.issues] == ["answer_mismatch"]

    def test_a_chapter_end_block_that_kept_one_of_two_groups_is_not_shifted(self):
        pages = {
            0: "# 第1章 SYNTH\n正文\n1. SYNTH a\n2. SYNTH b\n正文\n1. SYNTH c\n2. SYNTH d",
            1: "# 第2章 SYNTH\n正文",
        }
        answers = {0: "# 第1章\n1. SYNTH-R1\n2. SYNTH-R2\n1. SYNTH-R3\n2. SYNTH-R4"}
        rules = {
            "block_mode": "chapter_end",
            "problem_number": r"^(\d+)\.",
            "answer_number": r"^(\d+)\.",
        }
        run = _run(rules, pages, answers)[0]
        assert [p.number for p in run.problems] == ["1", "2"]
        assert all(not p.answer for p in run.problems)
        assert run.status == "needs_review"

    def test_numbered_steps_inside_an_answer_do_not_shift_the_keys(self):
        pages = {
            0: "# 第1章 SYNTH\n习题\n1. SYNTH a\n2. SYNTH b\n3. SYNTH c",
            1: "# 第2章 SYNTH\n正文",
        }
        answers = {0: "# 第1章\n1. SYNTH-R1\n2. 解：\n1. SYNTH 步骤\n2. SYNTH 步骤\n3. SYNTH-R3"}
        run = _run(self.RULES, pages, answers)[0]
        assert all(not p.answer for p in run.problems)
        assert run.issues[-1]["issue"] == "answer_alignment"

    def test_positions_skip_the_front_unit_and_need_equal_counts(self):
        sections = [BookSection("SYNTH 甲", 1, 1, 1), BookSection("SYNTH 乙", 2, 2, 1)]
        pages = {0: "SYNTH 前言", 1: "习题\n1. SYNTH a", 2: "习题\n1. SYNTH b"}
        book = MarkdownBook.load(pages, sections=sections)
        chapters = ChapterLayout().chapters(book)
        assert [c.synthetic for c in chapters] == [True, False, False]
        rules = {**self.RULES, "answer_chapter_heading": r"^第(\d+)章$"}
        spec = RuleSpec.parse(rules, needs_answers=True)

        def answers_for(text):
            region = AnswerRegion(book=MarkdownBook.load({0: text}, sections=[]))
            return [
                r.problems[0].answer if r.problems else None
                for r in RuleRunner().run(spec, book=book, chapters=chapters, answers=region)
            ]

        assert answers_for("第1章\n1. SYNTH-RA\n第2章\n1. SYNTH-RB") == [
            None,
            "SYNTH-RA",
            "SYNTH-RB",
        ]
        # Three answer chapters for two printed chapters: no positional guess at all.
        assert answers_for("第1章\n1. SYNTH-RA\n第2章\n1. SYNTH-RB\n第3章\n1. SYNTH-RC") == [
            None,
            "",
            "",
        ]


class TestLabelsAgainstPositions:
    def test_a_label_both_sides_print_must_agree_even_when_pairing_by_position(self):
        pages = {
            0: "# 2 SYNTH\nExercises 2A\n1. SYNTH a\nExercises 2B\n1. SYNTH b\nExercises 2C\n1. SYNTH c\n2. SYNTH d",
            1: "# 3 SYNTH\n正文",
        }
        answers = {0: "2B\n1. SYNTH-RB\n2C\n1. SYNTH-RC1\n2. SYNTH-RC2\n1. SYNTH-RX"}
        rules = {
            "block_mode": "heading",
            "block_start": [r"^Exercises"],
            "problem_number": r"^(\d+)\.",
            "answer_chapter_heading": r"^(\d+[A-Z])$",
            "answer_number": r"^(\d+)\.",
        }
        run = _run(rules, pages, answers)[0]
        assert run.alignment_issue == "section_label_mismatch" and not run.alignment_confirmed
        assert all(not p.answer for p in run.problems)
        assert run.status == "needs_review"


class TestStemBoundaries:
    RULES = {"block_mode": "heading", "block_start": [r"^习题"], "problem_number": r"^(\d+)\."}

    def test_a_markdown_heading_ends_the_statement(self):
        pages = {
            0: "# 第1章 SYNTH\n习题\n1. SYNTH a\nSYNTH 续\n## 9.3 SYNTH 小节\nSYNTH 正文不属于题目\n2. SYNTH b",
            1: "# 第2章\n正文",
        }
        run = _run(self.RULES, pages, None)[0]
        assert [p.lines for p in run.problems] == [["1. SYNTH a", "SYNTH 续"], ["2. SYNTH b"]]
        assert run.status == "ok"

    def test_a_tree_node_title_line_ends_the_statement(self):
        sections = [
            BookSection("第1章 SYNTH", 0, 0, 1),
            BookSection("SYNTH 本章小结", 0, 0, 2),
            BookSection("第2章 SYNTH", 1, 1, 1),
        ]
        pages = {
            0: "第1章 SYNTH\n习题\n1. SYNTH a\nSYNTH 本章小结\nSYNTH 小结正文\n2. SYNTH b",
            1: "第2章 SYNTH\n正文",
        }
        book = MarkdownBook.load(pages, sections=sections)
        spec = RuleSpec.parse(self.RULES, needs_answers=False)
        run = RuleRunner().run(
            spec,
            book=book,
            chapters=ChapterLayout().chapters(book),
            answers=AnswerRegion(book=None),
        )[0]
        assert run.chapter.title == "第1章 SYNTH"
        assert [p.lines for p in run.problems] == [["1. SYNTH a"], ["2. SYNTH b"]]

    def test_problem_numbers_rendered_as_headings_still_extract(self):
        pages = {
            0: "# 第9章 SYNTH\n正文\n## 9-1 SYNTH a\nSYNTH 题干一\n## 9-2 SYNTH b\nSYNTH 题干二",
            1: "# 第10章 SYNTH\n正文",
        }
        rules = {"block_mode": "chapter_end", "problem_number": r"^(\d+-\d+)\s"}
        run = _run(rules, pages, None)[0]
        assert [p.number for p in run.problems] == ["9-1", "9-2"]
        assert [p.lines for p in run.problems] == [
            ["9-1 SYNTH a", "SYNTH 题干一"],
            ["9-2 SYNTH b", "SYNTH 题干二"],
        ]
        assert run.status == "ok"

    def test_a_section_heading_is_not_read_as_problem_one(self):
        pages = {
            0: "# 第1章 SYNTH\n习题\n1. SYNTH a\n2. SYNTH b\n## 1.2 SYNTH\n正文",
            1: "# 第2章\n正文",
        }
        run = _run(self.RULES, pages, None)[0]
        assert [p.number for p in run.problems] == ["1", "2"] and run.status == "ok"

    def test_a_numbered_heading_followed_by_chinese_text_is_a_problem(self):
        # A CJK character after the number is the statement, not a continued designator: only ASCII continues a
        # heading number, so "## 1.求证 …" is problem 1 and not a heading to drop.
        pages = {
            0: "# 第1章 SYNTH\n习题\n## 1.求证 SYNTH 命题\nSYNTH 续行\n## 2、求 SYNTH 值",
            1: "# 第2章\n正文",
        }
        rules = {**self.RULES, "problem_number": r"^(\d+)[.、]"}
        run = _run(rules, pages, None)[0]
        assert [p.number for p in run.problems] == ["1", "2"]
        assert [p.lines for p in run.problems] == [
            ["1.求证 SYNTH 命题", "SYNTH 续行"],
            ["2、求 SYNTH 值"],
        ]
        assert run.status == "ok"

    def test_a_statement_that_still_holds_a_heading_is_not_posable(self):
        from deeptutor.learning.exercise_index import ExtractedProblem

        problem = ExtractedProblem("3", 1, 1, 0, 0, [], ["3. SYNTH", "## SYNTH 小节", "SYNTH"])
        assert problem.crosses_heading and not problem.posable


class TestAnswerChapterKeys:
    def test_letter_suffixed_section_answers_merge_into_their_chapter(self):
        pages = {
            0: "# 1 SYNTH\nExercises 1A\n1. SYNTH a\n2. SYNTH b\nExercises 1B\n1. SYNTH c",
            1: "# 2 SYNTH\nExercises 2A\n1. SYNTH d",
        }
        answers = {0: "1A\n1. SYNTH-R1\n2. SYNTH-R2\n1B\n1. SYNTH-R3\n2A\n1. SYNTH-R4"}
        rules = {
            "block_mode": "heading",
            "block_start": [r"^Exercises"],
            "problem_number": r"^(\d+)\.",
            "answer_chapter_heading": r"^(\d+[A-Z])$",
            "answer_number": r"^(\d+)\.",
        }
        first, second = _run(rules, pages, answers)
        assert [p.answer for p in first.problems] == ["SYNTH-R1", "SYNTH-R2", "SYNTH-R3"]
        assert [p.answer for p in second.problems] == ["SYNTH-R4"]
        assert first.status == second.status == "ok"

    def test_section_units_match_their_own_letter_designator(self):
        sections = [BookSection("1A SYNTH", 0, 0, 1), BookSection("1B SYNTH", 1, 1, 1)]
        book = MarkdownBook.load(
            {0: "Exercises 1A\n1. SYNTH a", 1: "Exercises 1B\n1. SYNTH b"}, sections=sections
        )
        answer_book = MarkdownBook.load({0: "1B\n1. SYNTH-RB\n1A\n1. SYNTH-RA"}, sections=[])
        spec = RuleSpec.parse(
            {
                "block_mode": "heading",
                "block_start": [r"^Exercises"],
                "problem_number": r"^(\d+)\.",
                "answer_chapter_heading": r"^(\d+[A-Z])$",
                "answer_number": r"^(\d+)\.",
            },
            needs_answers=True,
        )
        chapters = ChapterLayout().chapters(book)
        assert [c.label for c in chapters] == ["1A", "1B"]
        runs = RuleRunner().run(
            spec, book=book, chapters=chapters, answers=AnswerRegion(book=answer_book)
        )
        assert [run.problems[0].answer for run in runs] == ["SYNTH-RA", "SYNTH-RB"]


class TestRuleWriterRequest:
    def test_exercise_rules_calls_run_with_thinking_off_and_a_4000_token_budget(self, monkeypatch):
        from contextlib import contextmanager

        from deeptutor.learning.exercise_index import TaskModelRuleWriter
        from deeptutor.services import llm as llm_module
        from deeptutor.services.model_selection import tasks

        seen: dict = {}
        kinds: list = []

        async def fake_complete(**kwargs):
            seen.update(kwargs)
            return '{"tool": "submit_rules", "args": {}}'

        @contextmanager
        def fake_scope(kind):
            kinds.append(kind)
            yield None

        monkeypatch.setattr(llm_module, "complete", fake_complete, raising=False)
        monkeypatch.setattr(tasks, "task_llm_scope", fake_scope)
        messages = [{"role": "user", "content": "SYNTH"}]
        asyncio.run(TaskModelRuleWriter().reply(messages))
        assert kinds == [tasks.TaskKind.EXERCISE_RULES]
        assert seen["reasoning_effort"] == "none"
        assert seen["max_tokens"] == 4000
        assert seen["response_format"] == {"type": "json_object"}
        assert seen["messages"] == messages and seen["temperature"] == 0.0


class TestRegexSafety:
    def test_a_long_pattern_is_refused(self):
        with pytest.raises(RuleSpecError):
            SafePattern.compile("a" * 201, name="problem_number")

    def test_backreferences_are_refused(self):
        with pytest.raises(RuleSpecError):
            SafePattern.compile(r"^(\d)\1", name="problem_number")

    def test_a_number_pattern_needs_a_group(self):
        with pytest.raises(RuleSpecError):
            RuleSpec.parse(
                {"block_mode": "chapter_end", "problem_number": r"^\d+\."}, needs_answers=False
            )

    def test_unknown_fields_and_modes_are_refused(self):
        with pytest.raises(RuleSpecError):
            RuleSpec.parse({**RULES, "python": "print(1)"}, needs_answers=False)
        with pytest.raises(RuleSpecError):
            RuleSpec.parse({**RULES, "block_mode": "code"}, needs_answers=False)
        with pytest.raises(RuleSpecError):
            RuleSpec.parse(
                {"block_mode": "heading", "problem_number": r"^(\d+)"}, needs_answers=False
            )

    def test_answers_need_an_answer_number_pattern(self):
        with pytest.raises(RuleSpecError):
            RuleSpec.parse(
                {k: v for k, v in RULES.items() if k != "answer_number"}, needs_answers=True
            )

    def test_without_a_timeout_engine_nested_repeats_are_refused(self):
        with pytest.raises(RuleSpecError):
            SafePattern.compile(r"^(a+)+$", name="x", engine=None)
        assert SafePattern.compile(r"^(\d{1,3})\.", name="x", engine=None).groups == 1

    def test_lines_are_cut_before_matching(self):
        pattern = SafePattern.compile(r"^.*(END)$", name="x")
        assert pattern.match("a" * 500 + "END") is None

    def test_a_catastrophic_pattern_times_out_or_is_refused(self):
        if SafePattern.engine() is None:
            with pytest.raises(RuleSpecError):
                SafePattern.compile(r"^(a|aa)+$", name="x")
            return
        pattern = SafePattern.compile(r"^(a|aa)+$", name="x")
        with pytest.raises(RuleExecutionError) as caught:
            pattern.match("a" * 60 + "b")
        # The pattern (which can quote the book) never reaches the message that is logged.
        assert "(a|aa)" not in str(caught.value)

    @pytest.mark.parametrize("source", [r"^(a+)+$", r"^(a|aa)+$", r"^(?:x|xy)*z"])
    def test_without_a_timeout_engine_overlapping_repeats_are_refused(self, source):
        with pytest.raises(RuleSpecError):
            SafePattern.compile(source, name="x", engine=None)


def _loop(replies, *, answers=ANSWER_PAGES):
    inputs = _inputs(answers=answers)
    sample = SampleLocator().locate(inputs.chapters, inputs.candidates, inputs.answers, inputs.book)
    writer = ScriptedWriter(replies)
    result = asyncio.run(RuleAuthor(writer).author(inputs, sample))
    return result, writer


class TestToolLoop:
    def test_the_model_sees_tree_titles_candidates_and_sample_pages(self):
        result, writer = _loop([{"tool": "submit_rules", "args": {"rules": RULES}}])
        opening = writer.seen[0][1]["content"]
        assert "第1章 SYNTH甲章" in opening and "recurring" in opening
        assert "虚构练兵场" in opening and "SYNTH-P1-1" in opening and "SYNTH-A1-1" in opening
        assert result.submitted and result.calls == 1 and result.spec is not None

    def test_read_try_and_submit(self):
        result, writer = _loop(
            [
                {"tool": "read_pages", "args": {"book": "questions", "pages": [4]}},
                {"tool": "try_rules", "args": {"rules": RULES, "scope": "all"}},
                {"tool": "submit_rules", "args": {"rules": RULES}},
            ]
        )
        assert result.tools == ["read_pages", "try_rules", "submit_rules"]
        read = json.loads(writer.seen[1][-1]["content"])["tool_result"]
        assert "SYNTH-P2-2" in read["pages"]
        tried = json.loads(writer.seen[2][-1]["content"])["tool_result"]
        assert [c["problems"] for c in tried["chapters"]] == [3, 2, 0]
        assert tried["summary"]["problems"] == 5

    def test_errors_go_back_to_the_model(self):
        result, writer = _loop(
            [
                "not json",
                "still not json",
                {"tool": "try_rules", "args": {"rules": {**RULES, "problem_number": "("}}},
                {"tool": "submit_rules", "args": {"rules": RULES}},
            ]
        )
        # The first unparseable reply is asked again for free; the second one is answered with an error.
        assert "error" in json.loads(writer.seen[2][-1]["content"])["tool_result"]
        assert (
            "invalid regular expression"
            in json.loads(writer.seen[3][-1]["content"])["tool_result"]["error"]
        )
        assert result.submitted and result.calls == 3 and result.retries == 1

    def test_an_empty_reply_is_retried_once_without_spending_a_call(self):
        result, writer = _loop(["", {"tool": "submit_rules", "args": {"rules": RULES}}])
        assert (
            result.submitted and result.calls == 1 and result.retries == 1 and len(writer.seen) == 2
        )

    def test_arguments_beside_the_tool_name_are_accepted(self):
        result, writer = _loop(
            [
                {"tool": "read_pages", "book": "questions", "pages": [4]},
                {"tool": "try_rules", "rules": RULES, "scope": "all"},
                {"tool": "submit_rules", "rules": RULES},
            ]
        )
        assert "SYNTH-P2-2" in json.loads(writer.seen[1][-1]["content"])["tool_result"]["pages"]
        assert json.loads(writer.seen[2][-1]["content"])["tool_result"]["summary"]["problems"] == 5
        assert result.submitted and result.spec is not None

    def test_a_try_that_matches_nothing_tells_the_model_to_revise_from_the_pages(self):
        _result, writer = _loop(
            [
                {
                    "tool": "try_rules",
                    "args": {"rules": {**RULES, "block_start": ["^NOPE"]}, "scope": "all"},
                },
                {"tool": "submit_rules", "args": {"rules": RULES}},
            ]
        )
        tried = json.loads(writer.seen[1][-1]["content"])["tool_result"]
        assert tried["summary"]["problems"] == 0
        assert any("read_pages" in hint and "2" in hint for hint in tried["hints"])
        # The hint names candidate pages, never a heading word of its own.
        assert not any("虚构练兵场" in hint for hint in tried["hints"])

    def test_the_prompt_asks_for_a_try_by_the_third_call(self):
        _result, writer = _loop([{"tool": "submit_rules", "args": {"rules": RULES}}])
        assert "最迟第 3 次调用必须是 try_rules" in writer.seen[0][0]["content"]

    def test_the_loop_stops_at_the_call_limit_and_keeps_the_last_parsed_rules(self):
        result, writer = _loop([{"tool": "try_rules", "args": {"rules": RULES}}] * 20)
        assert result.calls == 8 and len(writer.seen) == 8
        assert not result.submitted and result.spec is not None

    def test_a_failing_model_ends_the_loop_without_rules(self):
        result, _writer = _loop([])
        assert result.spec is None and result.error.startswith("model_unavailable")


class FakeBooks:
    def __init__(self, books: dict[tuple[str, str], BookText]) -> None:
        self.books = books
        self.reads: list[tuple[str, str]] = []

    def read(self, kb_name, document_key):
        self.reads.append((kb_name, document_key))
        return self.books.get((kb_name, document_key))

    def fingerprint(self, kb_name, document_key):
        book = self.books.get((kb_name, document_key))
        return None if book is None else book.fingerprint


def _target(**overrides) -> IndexTarget:
    values = {
        "source_id": "src-1",
        "kb_name": "kb-a",
        "document_key": "doc-book",
        "solution_kb_name": "kb-a",
        "solution_document_key": "doc-solutions",
    }
    values.update(overrides)
    return IndexTarget(**values)


def _bank(tmp_path) -> QuestionBankStore:
    store = QuestionBankStore(tmp_path / "bank.sqlite3")
    for source_id in ("src-1", "src-2"):
        store.add_source(
            source_id,
            name="SYNTH",
            kind="textbook",
            kb_name="kb-a",
            document_key="doc-book",
            enabled=True,
            license_name="SYNTH-OWN-WORK",
            solution_kb_name="kb-a",
            solution_document_key="doc-solutions",
        )
    return store


def _books(pages=QUESTION_PAGES):
    return FakeBooks(
        {
            ("kb-a", "doc-book"): _book(pages),
            ("kb-a", "doc-solutions"): _book(ANSWER_PAGES, "answers"),
        }
    )


def _submit():
    return [{"tool": "submit_rules", "args": {"rules": RULES}}]


class TestBuildAndCache:
    def test_a_build_writes_chapters_problems_and_answers(self, tmp_path):
        store = _bank(tmp_path)
        writer = ScriptedWriter(_submit())
        builder = ExerciseIndexBuilder(store=store, books=_books(), writer=writer)
        summary = asyncio.run(builder.build(_target()))
        assert (
            summary["chapters"] == 2
            and summary["problems"] == 5
            and summary["answers_matched"] == 5
        )
        index = QuestionBankStore.read_exercise_index(store.path, ["src-1"])["src-1"]
        assert index["status"] == "ready"
        assert [c["status"] for c in index["chapters"]] == ["ok", "ok", "no_exercises"]
        problems = QuestionBankStore.read_exercise_problems(store.path, "src-1", "1")
        assert [p["number"] for p in problems] == ["1", "2", "3"]
        assert problems[0]["answer"] == "SYNTH-A1-1" and problems[0]["chunk_ids"] == ["p1"]

    def test_a_fresh_index_is_a_cache_hit(self, tmp_path):
        store = _bank(tmp_path)
        writer = ScriptedWriter(_submit())
        builder = ExerciseIndexBuilder(store=store, books=_books(), writer=writer)
        asyncio.run(builder.build(_target()))
        asyncio.run(builder.build(_target()))
        assert len(writer.seen) == 1

    def test_rules_are_shared_by_sources_on_the_same_book(self, tmp_path):
        store = _bank(tmp_path)
        writer = ScriptedWriter(_submit())
        builder = ExerciseIndexBuilder(store=store, books=_books(), writer=writer)
        asyncio.run(builder.build(_target()))
        summary = asyncio.run(builder.build(_target(source_id="src-2")))
        assert len(writer.seen) == 1 and summary["rules_cached"] is True

    def test_a_re_ocr_invalidates_the_index_and_the_rules(self, tmp_path):
        store = _bank(tmp_path)
        writer = ScriptedWriter(_submit() * 2)
        asyncio.run(
            ExerciseIndexBuilder(store=store, books=_books(), writer=writer).build(_target())
        )
        changed = dict(QUESTION_PAGES)
        changed[3] = (
            "虚构练兵场\n1. SYNTH-P2-1 求 SYNTH 丙量的值？\n2. SYNTH-P2-2 写出 SYNTH 序列？"
        )
        asyncio.run(
            ExerciseIndexBuilder(store=store, books=_books(changed), writer=writer).build(_target())
        )
        assert len(writer.seen) == 2
        stems = [
            p["stem"] for p in QuestionBankStore.read_exercise_problems(store.path, "src-1", "2")
        ]
        assert "求 SYNTH 丙量的值" in stems[0]

    def test_a_configuration_change_rebuilds(self, tmp_path):
        store = _bank(tmp_path)
        writer = ScriptedWriter(_submit() * 2)
        builder = ExerciseIndexBuilder(store=store, books=_books(), writer=writer)
        asyncio.run(builder.build(_target()))
        before = store.exercise_index_header("src-1")["config_hash"]
        asyncio.run(builder.build(_target(solution_kb_name="", solution_document_key="")))
        assert store.exercise_index_header("src-1")["config_hash"] != before
        assert len(writer.seen) == 2

    def test_no_rules_fails_the_index_and_marks_chapters(self, tmp_path):
        store = _bank(tmp_path)
        summary = asyncio.run(
            ExerciseIndexBuilder(store=store, books=_books(), writer=ScriptedWriter([])).build(
                _target()
            )
        )
        header = store.exercise_index_header("src-1")
        assert header["status"] == "failed" and summary["problems"] == 0
        assert QuestionBankStore.read_exercise_problems(store.path, "src-1", "1") == []

    def test_an_unindexed_book_is_a_failed_status(self, tmp_path):
        store = _bank(tmp_path)
        asyncio.run(
            ExerciseIndexBuilder(store=store, books=FakeBooks({}), writer=None).build(_target())
        )
        assert store.exercise_index_header("src-1")["error"] == "book_not_indexed"

    def test_answers_in_the_book_without_pages_never_read_the_whole_book(self, tmp_path):
        store = _bank(tmp_path)
        summary = asyncio.run(
            ExerciseIndexBuilder(
                store=store, books=_books(), writer=ScriptedWriter(_submit())
            ).build(_target(solution_kb_name="", solution_document_key="", include_answers=True))
        )
        assert summary["answer_error"] == "answer_pages_required"
        assert summary["answers_matched"] == 0

    def test_only_one_worker_can_claim_a_build(self, tmp_path):
        store = _bank(tmp_path)
        assert (
            store.claim_exercise_build("src-1", owner="worker-a", config_hash="h", stale_after=1800)
            is True
        )
        assert (
            store.claim_exercise_build("src-1", owner="worker-b", config_hash="h", stale_after=1800)
            is False
        )
        # A claim older than the stale limit belongs to a build that died: it may be taken over.
        assert (
            store.claim_exercise_build("src-1", owner="worker-b", config_hash="h", stale_after=0)
            is True
        )

    def test_a_late_build_that_lost_its_claim_cannot_overwrite(self, tmp_path):
        store = _bank(tmp_path)
        header = {"status": "ready", "config_hash": "h", "summary": {"chapters": 1}}
        assert store.claim_exercise_build("src-1", owner="old", config_hash="h", stale_after=1800)
        assert store.claim_exercise_build("src-1", owner="new", config_hash="h", stale_after=0)
        assert (
            store.replace_exercise_index(
                "src-1", owner="old", header=header, chapters=[], problems=[]
            )
            is False
        )
        assert store.exercise_index_header("src-1")["status"] == "building"
        assert (
            store.replace_exercise_index(
                "src-1", owner="new", header=header, chapters=[], problems=[]
            )
            is True
        )
        assert store.exercise_index_header("src-1")["status"] == "ready"

    def test_a_builder_skips_a_source_another_worker_is_building(self, tmp_path):
        store = _bank(tmp_path)
        store.claim_exercise_build("src-1", owner="someone-else", config_hash="h", stale_after=1800)
        writer = ScriptedWriter(_submit())
        asyncio.run(
            ExerciseIndexBuilder(store=store, books=_books(), writer=writer).build(_target())
        )
        assert writer.seen == [] and store.exercise_index_header("src-1")["status"] == "building"

    def test_jobs_build_in_the_background(self, tmp_path):
        store = _bank(tmp_path)
        writer = ScriptedWriter(_submit())
        jobs = ExerciseIndexJobs(
            lambda: ExerciseIndexBuilder(store=store, books=_books(), writer=writer)
        )

        async def scenario():
            assert jobs.schedule("src-1") is True
            assert (
                jobs.schedule("src-1") is True
            )  # queued while running: runs once more, as a no-op
            await jobs.wait("src-1")

        asyncio.run(scenario())
        assert store.exercise_index_header("src-1")["status"] == "ready"
        assert len(writer.seen) == 1
        assert ExerciseIndexJobs().schedule("src-1") is False  # no running loop


class TestEvaluation:
    def test_the_report_is_metadata_only(self):
        report = asyncio.run(
            ExtractionEvaluation(ScriptedWriter(_submit())).evaluate(
                QUESTION_PAGES, answer_pages=ANSWER_PAGES
            )
        )
        assert report["summary"]["problems"] == 5 and report["rules_written"] is True
        assert [c["status"] for c in report["chapters"]] == ["ok", "ok", "no_exercises"]
        assert report["chapters"][0]["answer_rate"] == 1.0
        text = json.dumps(report, ensure_ascii=False)
        for marker in ("SYNTH", "虚构练兵场", "甲章", "正文"):
            assert marker not in text

    def test_rules_are_never_in_the_report_only_in_memory(self):
        evaluation = ExtractionEvaluation(ScriptedWriter(_submit()))
        report = asyncio.run(evaluation.evaluate(QUESTION_PAGES))
        assert "rules" not in report and "虚构练兵场" not in json.dumps(report, ensure_ascii=False)
        assert evaluation.last_rules is not None
        assert evaluation.last_rules.to_json()["block_start"] == ["^虚构练兵场"]

    def test_answer_page_ranges_inside_the_book(self):
        pages = {
            **QUESTION_PAGES,
            5: "第1章\n1. SYNTH-R1\n2. SYNTH-R2\n3. SYNTH-R3\n第2章\n1. SYNTH-R4\n2. SYNTH-R5",
        }
        rules = {**RULES, "answer_chapter_heading": r"^第(\d+)章"}
        report = asyncio.run(
            ExtractionEvaluation(
                ScriptedWriter([{"tool": "submit_rules", "args": {"rules": rules}}])
            ).evaluate(
                pages,
                sections=[
                    BookSection("第1章", 0, 1),
                    BookSection("第2章", 2, 3),
                    BookSection("第3章", 4, 5),
                ],
                answer_page_ranges=[(5, 5)],
            )
        )
        assert report["summary"]["answers_matched"] == 5


class TestPerSectionRestartAndPartialReview:
    """Per-section numbering restarts are legal; gaps/duplicates only flag affected problems."""

    def test_per_section_restart_with_letter_and_decimal_headings_is_accepted_and_qualified(self):
        pages = {
            0: "# Chapter 1 SYNTH\n## 1.A\n1. SYNTH 1A-1\n2. SYNTH 1A-2\n## 1.B\n1. SYNTH 1B-1\n2. SYNTH 1B-2",
            1: "# Chapter 2 SYNTH\n习题 2.1\n1. SYNTH 2.1-1\n2. SYNTH 2.1-2\n习题 2.2\n1. SYNTH 2.2-1",
        }
        rules_whole = {"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}
        first_run = _run(rules_whole, pages, None)[0]
        assert first_run.status == "ok"
        assert first_run.issues == []
        assert [p.block for p in first_run.problems] == [1, 1, 2, 2]
        assert [first_run.qualified_number(p) for p in first_run.problems] == [
            "1.A:1",
            "1.A:2",
            "1.B:1",
            "1.B:2",
        ]

        rules_heading = {
            "block_mode": "heading",
            "block_start": [r"^习题"],
            "problem_number": r"^(\d+)\.",
        }
        second_run = _run(rules_heading, pages, None)[1]
        assert second_run.status == "ok"
        assert second_run.issues == []
        assert [second_run.qualified_number(p) for p in second_run.problems] == [
            "2.1:1",
            "2.1:2",
            "2.2:1",
        ]

    def test_gap_in_one_section_flags_only_affected_problems_and_excludes_from_index(
        self, tmp_path
    ):
        pages = {
            0: "# Chapter 1 SYNTH\n## 1.A\n1. SYNTH 1A-1\n3. SYNTH 1A-3\n4. SYNTH 1A-4\n## 1.B\n1. SYNTH 1B-1\n2. SYNTH 1B-2",
            1: "# Chapter 2 SYNTH\nSYNTH prose only",
        }
        rules = {"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}
        store = _bank(tmp_path)
        books = FakeBooks({("kb-a", "doc-book"): _book(pages)})
        writer = ScriptedWriter([{"tool": "submit_rules", "args": {"rules": rules}}])
        target = IndexTarget(source_id="src-1", kb_name="kb-a", document_key="doc-book")
        summary = asyncio.run(
            ExerciseIndexBuilder(store=store, books=books, writer=writer).build(target)
        )
        assert summary["chapters"] == 1
        # The gap at 1.A costs 1.A:1 (its statement may hold the lost "2.") and 1.A:3; 1.A:4 and 1.B survive.
        assert summary["problems"] == 3
        assert summary["needs_review"] == []
        stored = QuestionBankStore.read_exercise_problems(store.path, "src-1", "1")
        assert [p["number"] for p in stored] == ["1.A:4", "1.B:1", "1.B:2"]

    def test_duplicate_within_one_section_flags_only_those_problems(self):
        pages = {
            0: "# Chapter 1 SYNTH\n## 1.A\n1. SYNTH 1A-1\n2. SYNTH 1A-2a\n2. SYNTH 1A-2b\n3. SYNTH 1A-3\n## 1.B\n1. SYNTH 1B-1\n2. SYNTH 1B-2",
            1: "# Chapter 2 SYNTH\nSYNTH prose",
        }
        rules = {"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}
        run = _run(rules, pages, None)[0]
        assert run.status == "ok"
        assert [p.needs_review for p in run.problems] == [False, True, True, False, False, False]
        assert [p.posable for p in run.problems] == [True, False, False, True, True, True]
        assert [issue["issue"] for issue in run.issues] == ["duplicate_number"]

    def test_a_duplicate_far_from_its_twin_also_flags_the_problem_before_it(self):
        pages = {
            0: "# Chapter 1 SYNTH\n1. SYNTH a\n2. SYNTH b\n3. SYNTH c\n2. SYNTH dup\n5. SYNTH e\n6. SYNTH f",
            1: "# Chapter 2 SYNTH\nSYNTH prose",
        }
        run = _run({"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, pages, None)[0]
        assert [p.needs_review for p in run.problems] == [
            False,
            True,
            True,
            True,
            True,
            False,
        ]
        assert [issue["issue"] for issue in run.issues] == ["duplicate_number", "numbering_gap"]
        assert run.status == "ok" and run.usable == 2

    def test_chapter_with_all_problems_bad_still_needs_review(self):
        pages = {
            0: "# Chapter 1 SYNTH\n## 1.A\n2. SYNTH bad-start\n4. SYNTH bad-gap",
            1: "# Chapter 2 SYNTH\n## 2.A\n1. SYNTH dup-1\n1. SYNTH dup-2",
        }
        rules = {"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}
        first, second = _run(rules, pages, None)
        assert first.status == "needs_review"
        assert all(p.needs_review and not p.posable for p in first.problems)
        assert second.status == "needs_review"
        assert all(p.needs_review and not p.posable for p in second.problems)

    def test_a_block_that_does_not_start_at_one_flags_its_first_problem(self):
        # A block opening at "2." lost its first marker; nothing before it in the block can be its neighbour.
        pages = {
            0: "# Chapter 1 SYNTH\n2. SYNTH a\n3. SYNTH b",
            1: "# Chapter 2 SYNTH\nSYNTH prose",
        }
        run = _run({"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, pages, None)[0]
        assert [p.needs_review for p in run.problems] == [True, False]
        assert run.issues[0]["issue"] == "does_not_start_at_one"
        assert run.status == "ok" and run.usable == 1

    def test_a_single_block_chapter_keeps_plain_numbers_though_its_heading_is_labelled(self):
        # Section-qualifying a chapter that has one block would change every exercise id of an
        # already-seen chapter, so the label is only used where numbering really restarts.
        pages = {
            0: "# Chapter 1 SYNTH\n习题 1.1\n1. SYNTH a\n2. SYNTH b",
            1: "# Chapter 2 SYNTH\nSYNTH prose",
        }
        rules = {"block_mode": "heading", "block_start": [r"^习题"], "problem_number": r"^(\d+)\."}
        run = _run(rules, pages, None)[0]
        assert [run.qualified_number(problem) for problem in run.problems] == ["1", "2"]

    def test_an_unlabelled_chapter_keeps_plain_numbers(self):
        pages = {
            0: "# Chapter 1 SYNTH\n1. SYNTH a\n2. SYNTH b",
            1: "# Chapter 2 SYNTH\nSYNTH prose",
        }
        run = _run({"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, pages, None)[0]
        assert [run.qualified_number(problem) for problem in run.problems] == ["1", "2"]

    def test_two_blocks_with_the_same_section_label_are_told_apart_by_ordinal(self):
        # A repeated designator in the OCR makes a label prefix collide; the block ordinal never does.
        pages = {
            0: "# Chapter 1 SYNTH\n## 1.A\n1. SYNTH a\n2. SYNTH b\n## 1.A\n1. SYNTH c",
            1: "# Chapter 2 SYNTH\nSYNTH prose",
        }
        run = _run({"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, pages, None)[0]
        assert [run.qualified_number(problem) for problem in run.problems] == [
            "s1:1",
            "s1:2",
            "s2:1",
        ]

    def test_a_heading_without_a_section_label_does_not_confirm_a_restart(self):
        # "### Hint" inside a problem followed by a numbered list is not a new section, and no tree node sits on
        # the page to confirm the restart: the chapter is checked by hand instead of being trusted.
        sections = [BookSection("第1章 SYNTH", 0, 0, 1), BookSection("第2章 SYNTH", 1, 1, 1)]
        pages = {
            0: "第1章 SYNTH\n1. SYNTH a\n2. SYNTH b\n### Hint\n1. SYNTH 步骤\n2. SYNTH 步骤",
            1: "第2章 SYNTH\n正文",
        }
        book = MarkdownBook.load(pages, sections=sections)
        spec = RuleSpec.parse(
            {"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, needs_answers=False
        )
        runs = RuleRunner().run(
            spec,
            book=book,
            chapters=ChapterLayout().chapters(book),
            answers=AnswerRegion(book=None),
        )
        from deeptutor.learning.exercise_index import IndexAudit

        IndexAudit().check(runs, needs_answers=False)
        assert [p.block for p in runs[0].problems] == [1, 1, 2, 2]
        assert runs[0].unconfirmed_restarts == ["1"]
        assert runs[0].status == "needs_review"
        assert runs[0].issues[0]["issue"] == "unconfirmed_restart"

    def test_a_section_label_heading_confirms_a_restart_without_a_tree_node(self):
        sections = [BookSection("第1章 SYNTH", 0, 0, 1), BookSection("第2章 SYNTH", 1, 1, 1)]
        pages = {
            0: "第1章 SYNTH\n## 习题 1.1\n1. SYNTH a\n2. SYNTH b\n## 习题 1.2\n1. SYNTH c",
            1: "第2章 SYNTH\n正文",
        }
        book = MarkdownBook.load(pages, sections=sections)
        spec = RuleSpec.parse(
            {"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}, needs_answers=False
        )
        runs = RuleRunner().run(
            spec,
            book=book,
            chapters=ChapterLayout().chapters(book),
            answers=AnswerRegion(book=None),
        )
        from deeptutor.learning.exercise_index import IndexAudit

        IndexAudit().check(runs, needs_answers=False)
        assert runs[0].unconfirmed_restarts == [] and runs[0].status == "ok"
        assert [runs[0].qualified_number(p) for p in runs[0].problems] == [
            "1.1:1",
            "1.1:2",
            "1.2:1",
        ]

    def test_a_gap_with_an_answer_book_flags_the_neighbour_not_the_chapter(self):
        pages = {
            0: "# 第1章 SYNTH\n习题\n1. SYNTH a\n3. SYNTH c\n4. SYNTH d",
            1: "# 第2章 SYNTH\n正文",
        }
        answers = {0: "# 第1章\n1. SYNTH-R1\n3. SYNTH-R3\n4. SYNTH-R4"}
        rules = {
            "block_mode": "heading",
            "block_start": [r"^习题"],
            "problem_number": r"^(\d+)\.",
            "answer_number": r"^(\d+)\.",
        }
        run = _run(rules, pages, answers)[0]
        assert [p.needs_review for p in run.problems] == [True, True, False]
        # The keys still attach by the printed numbers; only the usable problems count for the match rate.
        assert [p.answer for p in run.problems] == ["SYNTH-R1", "SYNTH-R3", "SYNTH-R4"]
        assert run.usable == 1 and run.answered == 1
        assert run.status == "ok"
        assert [issue["issue"] for issue in run.issues] == ["numbering_gap"]

    def test_an_answer_book_naming_the_lost_problem_still_blocks_the_chapter(self):
        # Nothing to attach answer "2." to: the alignment safeguard is unchanged and the chapter needs review.
        pages = {
            0: "# 第1章 SYNTH\n习题\n1. SYNTH a\n3. SYNTH c\n4. SYNTH d",
            1: "# 第2章 SYNTH\n正文",
        }
        answers = {0: "# 第1章\n1. SYNTH-R1\n2. SYNTH-R2\n3. SYNTH-R3\n4. SYNTH-R4"}
        rules = {
            "block_mode": "heading",
            "block_start": [r"^习题"],
            "problem_number": r"^(\d+)\.",
            "answer_number": r"^(\d+)\.",
        }
        run = _run(rules, pages, answers)[0]
        assert all(not p.answer for p in run.problems)
        assert run.status == "needs_review"
        assert run.issues[-1] == {
            "issue": "answer_alignment",
            "reason": "answer_number_without_problem",
        }

    def test_a_flagged_problem_does_not_prop_up_the_answer_rate(self):
        pages = {
            0: "# 第1章 SYNTH\n习题\n1. SYNTH a\n2. SYNTH b\n2. SYNTH dup\n3. SYNTH c\n4. SYNTH d",
            1: "# 第2章 SYNTH\n正文",
        }
        answers = {0: "# 第1章\n1. SYNTH-R1\n2. SYNTH-R2\n3. SYNTH-R3"}
        rules = {
            "block_mode": "heading",
            "block_start": [r"^习题"],
            "problem_number": r"^(\d+)\.",
            "answer_number": r"^(\d+)\.",
        }
        run = _run(rules, pages, answers)[0]
        # usable 1, 3, 4 of which 1 and 3 matched: 2/3, not 4/5 counting the flagged duplicate twice.
        assert run.usable == 3 and run.answered == 2
        assert round(run.answer_rate, 3) == 0.667
        assert run.status == "needs_review"
        mismatch = next(issue for issue in run.issues if issue["issue"] == "answer_mismatch")
        assert mismatch["matched"] == 2 and mismatch["problems"] == 3


class TestFulltextIndexBookText:
    def test_fingerprint_and_read_use_library_search_readers(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from deeptutor.learning.exercise_index import FulltextIndexBookText
        from deeptutor.services.rag import library_search_readers
        from deeptutor.services.rag.pipelines.library_search import parse_signatures
        from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

        kb_dir = tmp_path / "kbs" / "books"
        kb_dir.mkdir(parents=True)
        monkeypatch.setattr(
            "deeptutor.access.knowledge.admin_kb_manager",
            lambda: SimpleNamespace(get_knowledge_base_path=lambda name: str(kb_dir)),
        )
        monkeypatch.setattr(
            library_search_readers,
            "read_document_inventory",
            lambda path: [
                {
                    "document_key": "doc-1",
                    "versions": [{"source_digest": "digest-a", "passage_count": 2}],
                }
            ],
        )
        monkeypatch.setattr(
            parse_signatures,
            "read_parse_signatures",
            lambda path: {"doc-1": {"source_digest": "digest-a", "parser_signature": "sig-1"}},
        )
        monkeypatch.setattr(
            library_search_readers,
            "read_document_passages",
            lambda path, document_key, *, source_digest=None: [
                {"chunk_id": "c2", "page_index": 1, "content": "page one"},
                {"chunk_id": "c0", "page_index": None, "content": "skip"},
                {"chunk_id": "c1", "page_index": 0, "content": "page zero"},
            ],
        )
        monkeypatch.setattr(
            TreeCatalogBuilder,
            "document_sections",
            lambda resource, document_key: SimpleNamespace(
                sections=[{"title": "Ch 1", "start_page": 0, "end_page": 1, "level": 1}]
            ),
        )

        reader = FulltextIndexBookText()
        assert reader.fingerprint("books", "missing") is None
        assert reader.read("books", "missing") is None
        assert reader.fingerprint("books", "doc-1") == "digest-a:sig-1"

        book = reader.read("books", "doc-1")
        assert book is not None
        assert book.fingerprint == "digest-a:sig-1"
        assert sorted(book.pages) == [0, 1]
        assert len(book.sections) == 1
        assert book.sections[0].title == "Ch 1"
