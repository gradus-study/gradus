# Modified by the Gradus project, 2026.
"""Differential and scaling regressions for persisted emphasis insertions."""

from random import Random
import re

import pytest

from deeptutor.services.session._turn_runtime_shared import (
    _is_emphasis_normal_character,
    _is_emphasis_punctuation_or_symbol,
    _paired_emphasis_delimiters,
    _protected_spans,
    _repair_chinese_emphasis_for_persistence,
    _repair_chinese_emphasis_line,
)
from tests._support.timing import assert_scales_linearly


# Preserve the pre-change insertion algorithm as a differential oracle.
def _old_repair_chinese_emphasis_line(line: str) -> str:
    insertions: set[int] = set()
    for marker, left_opener, right_closer in _paired_emphasis_delimiters(line):
        left_before = line[left_opener - 1] if left_opener else None
        left_inside = (
            line[left_opener + len(marker)] if left_opener + len(marker) < len(line) else None
        )
        right_inside = line[right_closer - 1] if right_closer else None
        right_after_index = right_closer + len(marker)
        right_after = line[right_after_index] if right_after_index < len(line) else None

        left_needs_space = _is_emphasis_normal_character(
            left_before
        ) and _is_emphasis_punctuation_or_symbol(left_inside)
        right_needs_space = _is_emphasis_punctuation_or_symbol(
            right_inside
        ) and _is_emphasis_normal_character(right_after)
        if left_needs_space:
            insertions.add(left_opener)
        if right_needs_space:
            insertions.add(right_after_index)

        # Only mirror a required repair onto the other marker in THIS pair.
        if left_needs_space != right_needs_space:
            if _is_emphasis_normal_character(right_inside) and _is_emphasis_normal_character(
                right_after
            ):
                insertions.add(right_after_index)
            elif _is_emphasis_normal_character(left_before) and _is_emphasis_normal_character(
                left_inside
            ):
                insertions.add(left_opener)

    for index in sorted(insertions, reverse=True):
        line = f"{line[:index]} {line[index:]}"
    return line


def _old_repair_chinese_emphasis_for_persistence(content: str, language: str) -> str:
    if not content or not str(language or "").lower().startswith(("zh", "ja", "ko")):
        return content
    if "\x00" in content:
        return content
    protected: list[str] = []

    pieces: list[str] = []
    cursor = 0
    for start, end in _protected_spans(content):
        pieces.append(content[cursor:start])
        protected.append(content[start:end])
        pieces.append(f"\x00CJK_PROTECTED_{len(protected) - 1}\x00")
        cursor = end
    pieces.append(content[cursor:])
    masked = "".join(pieces)
    repaired = "\n".join(_old_repair_chinese_emphasis_line(line) for line in masked.split("\n"))
    return re.sub(
        r"\x00CJK_PROTECTED_(\d+)\x00",
        lambda match: protected[int(match.group(1))],
        repaired,
    )


@pytest.mark.parametrize("language", ["zh", "zh-CN", "ZH-TW", "ja", "ko", "en", "", None])
def test_generated_answers_match_old_insertions_byte_for_byte(language: str | None) -> None:
    random = Random(655)
    fragments = (
        "",
        "中文*，重点*内容",
        "前**“结论”**后",
        "前*重点，*后",
        "前**重点**后",
        "前***，嵌套***后",
        "前*，重*文**，要**后",
        "つまり、**「関連」**です",
        "**“단어”**는",
        "* 不是强调 *",
        r"\*，转义\*",
        r"\\**“双反斜杠”**后",
        "$中文*，公式*内容$",
        "$$中文**“公式”**内容$$",
        r"\(中文*，公式*内容\)",
        "\\[中文**“公式”**内容\nx+y\\]",
        r"\$价格5 与 $x+\$y$",
        "`中文*，代码*内容 $x$`",
        "```python\n# 中文**“代码”**内容\nprice = '$5'\n```",
        "`未闭合",
        r"\(未闭合",
        "*",
        "**",
        "***",
        "中日한글A9🙂，。！？“”()[]",
        "\t",
        "\n",
        "\r\n",
        " ",
    )
    alphabet = "中文日本한글AZ09🙂，。！？“”（）*_`$\\()[] \t\r\n"
    contents = ["", "\x00CJK_PROTECTED_0\x00中文*，重点*内容"]
    for _ in range(1_000):
        contents.append("".join(random.choices(fragments, k=random.randrange(1, 25))))
        contents.append("".join(random.choices(alphabet, k=random.randrange(200))))

    for content in contents:
        actual = _repair_chinese_emphasis_for_persistence(content, language)
        expected = _old_repair_chinese_emphasis_for_persistence(content, language)
        assert actual.encode("utf-8") == expected.encode("utf-8"), repr(content)
        for line in content.split("\n"):
            assert _repair_chinese_emphasis_line(line).encode("utf-8") == (
                _old_repair_chinese_emphasis_line(line).encode("utf-8")
            ), repr(line)


def test_many_insertions_scale_linearly() -> None:
    # One long line forces 50,000 insertions; line splitting cannot hide copying.
    content = "中文*，重*内容" * 25_000
    expected = "中文 *，重* 内容" * 25_000
    assert len(content) == 200_000

    actual = _repair_chinese_emphasis_for_persistence(content, "zh")
    assert actual.encode("utf-8") == expected.encode("utf-8")
    assert_scales_linearly(
        lambda text: _repair_chinese_emphasis_for_persistence(text, "zh"),
        lambda n: "中文*，重*内容" * n,
        25_000,
    )
