"""Reservation ratio setting, header locator, harness."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib.util
from pathlib import Path
import sqlite3

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.position import ExerciseHeaderLocator

ROOT = Path(__file__).resolve().parents[3]


def test_config_ratio_default_and_env() -> None:
    assert LibrarySearchConfig().concept_reserve_ratio == 0.0
    config = LibrarySearchConfig.from_env({"DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_RESERVE_RATIO": "0.7"})
    assert config.concept_reserve_ratio == 0.7


def _locator(rows: list[tuple[int, int, str]]) -> ExerciseHeaderLocator:
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE chunks (id INTEGER, file_name TEXT, document_key TEXT, source_digest TEXT, page TEXT, "
        "page_label TEXT, page_index INTEGER, section TEXT, locator_kind TEXT, content TEXT, block_ids TEXT, "
        "page_source TEXT, alignment_score REAL, alignment_method TEXT, reference_text TEXT)"
    )
    for chunk_id, page_index, content in rows:
        connection.execute(
            "INSERT INTO chunks VALUES (?, 'f', 'd.md', 'x', ?, ?, ?, '', 'page', ?, '[]', NULL, NULL, NULL, '')",
            (chunk_id, str(page_index), str(page_index), page_index, content),
        )
    return ExerciseHeaderLocator(connection)


def _row(chunk_id: int, content: str, document: str = "d.md") -> dict:
    return {"chunk_id": chunk_id, "document_key": document, "content": content}


def test_header_locator_finds_the_section_start_in_the_same_document() -> None:
    locator = _locator([
        (1, 0, "第一章 说明"),
        (2, 1, "EXERCISES\n1. 证明 甲"),
        (3, 2, "2. Prove that there is no rational number whose square is 12."),
    ])
    row = _row(3, "2. Prove that there is no rational number whose square is 12.")
    # A bare header line takes the printed chapter of the nearest chapter heading in front.
    assert locator.header(row) == "Chapter 1 EXERCISES"
    assert locator.header(_row(2, "EXERCISES\n1. 证明 甲")) == ""


def test_header_locator_labels_a_chinese_bare_header_with_the_chapter() -> None:
    locator = _locator([(0, 0, "第三章 级数"), (1, 1, "练习\n1. 证明 甲"), (2, 2, "2. 证明 乙 成立")])
    assert locator.header(_row(2, "2. 证明 乙 成立")) == "第3章 练习"


def test_header_locator_keeps_a_header_that_already_has_a_number() -> None:
    locator = _locator([(1, 1, "说明文字若干。\n第六章 习题\n1. 证明 级数 收敛"), (2, 2, "2. 证明 一致收敛 的 判别法")])
    assert locator.header(_row(2, "2. 证明 一致收敛 的 判别法")) == "第六章 习题"
    numbered = _locator([(1, 1, "说明文字若干。\n习题 7.1\n1. 求 极限"), (2, 2, "2. 求 导数")])
    assert numbered.header(_row(2, "2. 求 导数")) == "习题 7.1"
    english = _locator([
        (1, 1, "Some introductory prose about limits.\nChapter 6 EXERCISES\n1. Prove it."),
        (2, 2, "2. Show that the series converges."),
    ])
    assert english.header(_row(2, "2. Show that the series converges.")) == "Chapter 6 EXERCISES"


def test_header_locator_uses_the_nearest_start_only_in_its_own_document() -> None:
    locator = _locator([
        (1, 1, "intro\n第一章 习题\n1. 甲"),
        (2, 2, "2. 乙 成立"),
        (3, 3, "说明\n第二章 习题\n1. 丙"),
        (4, 4, "2. 丁 成立"),
    ])
    assert locator.header(_row(2, "2. 乙 成立")) == "第一章 习题"
    assert locator.header(_row(4, "2. 丁 成立")) == "第二章 习题"
    assert locator.header(_row(2, "2. 乙 成立", document="other.md")) == ""


def test_header_locator_truncates_a_long_start_line_to_120_characters() -> None:
    long_line = "习题 1.1 " + "很长的节标题文字" * 30
    locator = _locator([(1, 1, f"说明\n{long_line}\n1. 甲"), (2, 2, "2. 乙 成立")])
    header = locator.header(_row(2, "2. 乙 成立"))
    assert 0 < len(header) <= 120 and "\n" not in header and header in long_line


def test_chapter_qualified_long_one_line_start_needs_no_shape_check() -> None:
    line = "第六章 习题 " + "级数与一致收敛性的综合训练题目说明" * 8 + " 说明"
    locator = _locator([(1, 1, line), (2, 2, "2. 证明 一致收敛 的 判别法")])
    row = _row(2, "2. 证明 一致收敛 的 判别法")
    header = locator.header(row)
    assert 0 < len(header) <= 120 and line.startswith(header) and header.startswith("第六章 习题")
    assert locator.header(_row(1, line)) == ""
    english = _locator([(1, 1, "Chapter 6 Exercises " + "x " * 80), (2, 2, "2. Show that f is open.")])
    assert english.header(_row(2, "2. Show that f is open.")).startswith("Chapter 6 Exercises")
    section = _locator([(1, 1, "§3 Exercises " + "x " * 80), (2, 2, "2. Show that f is open.")])
    assert section.header(_row(2, "2. Show that f is open.")).startswith("§3 Exercises")


def test_dotted_label_long_one_line_start_is_strong_but_a_bare_int_label_is_not_a_header() -> None:
    line = "习题 1.1 " + "很长的节标题文字" * 30 + " 说明"
    locator = _locator([(1, 1, line), (2, 2, "2. 证明 乙 成立")])
    assert locator.header(_row(2, "2. 证明 乙 成立")).startswith("习题 1.1")
    weak = _locator([(1, 1, "习题 3 " + "很长的节标题文字" * 30), (2, 2, "2. 证明 乙 成立")])
    assert weak.header(_row(2, "2. 证明 乙 成立")) == ""


def test_equation_numbers_and_enumerations_do_not_trigger() -> None:
    plain = _locator([(1, 1, "一般 说明 文字"), (2, 2, "由 此 得 (61) 和 (a) 两式 成立")])
    assert plain.header(_row(2, "由 此 得 (61) 和 (a) 两式 成立")) == ""


def test_new_stop_rules_end_the_section() -> None:
    for stop in (
        "**4.3. The Functional Equation.**\n2. 证明 乙",
        "3. THE GAMMA FUNCTION\n2. 证明 乙",
        "Theorem 11. Let f be analytic.\n2. 证明 乙",
        "2 B Bases\nLet V be a vector space. 2. 证明 乙",
    ):
        locator = _locator([(1, 1, "EXERCISES\n1. 证明 甲"), (2, 2, stop), (3, 3, "2. 证明 丙 成立")])
        assert locator.header(_row(2, stop)) == "", stop
        assert locator.header(_row(3, "2. 证明 丙 成立")) == "", stop


def test_header_of_another_chapter_is_never_attached() -> None:
    locator = _locator([
        (1, 1, "EXERCISES\n1. 证明 甲"),
        (2, 2, "Chapter 2\nSome opening text. 2. 证明 乙 成立"),
    ])
    assert locator.header(_row(2, "Chapter 2\nSome opening text. 2. 证明 乙 成立")) == ""


def test_prose_and_per_item_lines_are_not_headers() -> None:
    for text in (
        "Exercise 35 in Section 6A gives the result.\n1. Prove it.",
        "Exercise 27 contains a more general result.\n1. Prove it.",
        "As shown above, see Exercises 3.2 for more.\n1. Prove it.",
        "习题 3 的结果表明 上述 命题。\n1. 证明 它",
        "Exercise 5 Prove that x is real.\n1. Prove it.",
        "练习 2 求证 等式 成立。\n1. 证明 它",
    ):
        locator = _locator([(1, 1, text), (2, 2, "2. Prove another thing.")])
        assert locator.header(_row(2, "2. Prove another thing.")) == "", text


def test_item_six_thinking_questions_section_is_a_header_form() -> None:
    locator = _locator([(1, 1, "思考题\n1. 简述 心脏 的 位置"), (2, 2, "2. 简述 肺 的 分叶")])
    assert locator.header(_row(2, "2. 简述 肺 的 分叶")) == "思考题"


def test_window_member_header_is_attached_once() -> None:
    from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline

    connection = sqlite3.connect(":memory:")
    locator = _locator([(0, 0, "CHAPTER 1 The Reals"), (1, 1, "EXERCISES\n1. 证明 甲"), (2, 2, "2. 证明 乙 成立")])
    candidate = {
        "window_of": ["x"],
        "document_key": "d.md",
        "content": "2. 证明 乙 成立",
        "_window_members": [{"chunk_id": 2, "document_key": "d.md", "content": "2. 证明 乙 成立", "page_index": 2}],
    }
    header = next(found for found in (locator.header(m) for m in candidate["_window_members"]) if found)
    assert header == "Chapter 1 EXERCISES"
    candidate["exercise_section_header"] = header
    source = LibrarySearchPipeline._source(LibrarySearchPipeline.__new__(LibrarySearchPipeline), candidate)
    assert source["text"] == "Chapter 1 EXERCISES\n2. 证明 乙 成立"
    assert source["section_header"] == "Chapter 1 EXERCISES"
    connection.close()


def test_chapter_label_is_the_printed_chapter_never_the_scanner_ordinal() -> None:
    # Two exercise sections inside one printed chapter: the second has no chapter heading of its own
    # between the previous exercise section and itself, so it stays bare (an ordinal would say "Chapter 2").
    locator = _locator([
        (1, 1, "Chapter 5 Sorting"),
        (2, 2, "EXERCISES\n1. 证明 甲"),
        (3, 3, "2. 证明 乙 成立"),
        (4, 4, "更多 说明 文字"),
        (5, 5, "EXERCISES\n1. 证明 丙"),
        (6, 6, "2. 证明 丁 成立"),
    ])
    assert locator.header(_row(3, "2. 证明 乙 成立")) == "Chapter 5 EXERCISES"
    assert locator.header(_row(6, "2. 证明 丁 成立")) == "EXERCISES"


def test_chapter_heading_forms_and_toc_lines() -> None:
    toc = _locator([
        (1, 1, "Chapter 1 The Real and Complex Number Systems 1\nChapter 2 Basic Topology 24"),
        (2, 2, "EXERCISES\n1. Prove it."),
        (3, 3, "2. Prove another."),
    ])
    assert toc.header(_row(3, "2. Prove another.")) == "EXERCISES"
    caps = _locator([(1, 1, "2 BASIC TOPOLOGY\n\ntext"), (2, 2, "EXERCISES\n1. Prove it."), (3, 3, "2. Prove another.")])
    assert caps.header(_row(3, "2. Prove another.")) == "Chapter 2 EXERCISES"
    prose = _locator([(1, 1, "Chapter 3 shows that x"), (2, 2, "EXERCISES\n1. Prove it."), (3, 3, "2. Prove another.")])
    assert prose.header(_row(3, "2. Prove another.")) == "EXERCISES"


def test_dotted_label_prose_is_weak_and_english_singular_exercise_is_not_a_start() -> None:
    prose = "Exercises 7.5 and 7.6 show some examples of this socket option."
    locator = _locator([(1, 1, prose), (2, 2, "2. Prove another.")])
    assert locator.header(_row(2, "2. Prove another.")) == ""
    single = _locator([(1, 1, "Exercise 1.3: Phase Velocity to Uniform Plane Wave\n1. Prove it."), (2, 2, "2. Prove another.")])
    assert single.header(_row(2, "2. Prove another.")) == ""
    plural = _locator([(1, 1, "Exercises 1.3: Phase Velocity\n1. Prove it."), (2, 2, "2. Prove another.")])
    assert plural.header(_row(2, "2. Prove another.")) == "Exercises 1.3: Phase Velocity"
