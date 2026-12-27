"""Compatibility and latency regressions for persisted answer protection."""

from collections.abc import Iterator
from random import Random
import re

import pytest

from deeptutor.services.session.turn_runtime import (
    protected_spans,
    repair_chinese_emphasis_for_persistence,
)
from tests._support.timing import assert_scales_linearly
from tests.services.session.test_persistence_emphasis_insertions import (
    _old_repair_chinese_emphasis_line,
)

# Keep the original expression as a reference ONLY for small,
# well-formed answers; never run it on the adversarial fixtures below.
_OLD_PROTECTED_SPAN_RE = re.compile(
    r"```[\s\S]*?```|`[^`\n]*`|"
    r"\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)|"
    r"\$\$[\s\S]*?\$\$|\$(?!\s)(?:\\.|[^$\n])*?(?<!\s)\$"
)


def _old_span_matches(
    content: str, *, honor_dollar_escapes: bool = False
) -> Iterator[re.Match[str]]:
    cursor = 0
    while (match := _OLD_PROTECTED_SPAN_RE.search(content, cursor)) is not None:
        if honor_dollar_escapes and match[0].startswith("$"):
            prefix = content[: match.start()]
            if (len(prefix) - len(prefix.rstrip("\\"))) % 2:
                # Escaped openers are rejected on purpose; retain the old
                # regex for every candidate and retry just after this dollar.
                cursor = match.start() + 1
                continue
        yield match
        cursor = match.end()


def _old_repair(content: str, language: str, *, honor_dollar_escapes: bool = False) -> str:
    if not content or not language.lower().startswith(("zh", "ja", "ko")) or "\x00" in content:
        return content
    protected: list[str] = []

    pieces: list[str] = []
    cursor = 0
    for match in _old_span_matches(content, honor_dollar_escapes=honor_dollar_escapes):
        pieces.append(content[cursor : match.start()])
        protected.append(match[0])
        pieces.append(f"\x00CJK_PROTECTED_{len(protected) - 1}\x00")
        cursor = match.end()
    pieces.append(content[cursor:])
    masked = "".join(pieces)
    repaired = "\n".join(_old_repair_chinese_emphasis_line(line) for line in masked.split("\n"))
    return re.sub(
        r"\x00CJK_PROTECTED_(\d+)\x00",
        lambda match: protected[int(match[1])],
        repaired,
    )


@pytest.mark.parametrize("language", ["zh", "zh-CN", "ja", "ko", "en"])
@pytest.mark.parametrize(
    "content",
    [
        "",
        "由此得到中文*，重点*内容，且**“结论”**成立。",
        "中文***，嵌套强调***内容；* 不是强调 *。",
        r"转义星号 \*，保留 \**原样**，中文*，重点*内容。",
        "行内公式 $x^2+y^2=1$，中文*，重点*内容。",
        r"系数为 $\alpha+\beta=\gamma$，**“结论”**成立。",
        r"公式 $x+\text{中文*，重点*内容}$，中文*，重点*内容。",
        r"公式 $x+\text{价格 \$5}$，中文*，重点*内容。",
        "显示公式：\n$$\nA=\\begin{pmatrix}1&2\\\\3&4\\end{pmatrix}\n$$\n**“可逆”**成立。",
        r"用 \(x=\alpha\) 与 \[y=\beta\]，中文*，重点*内容。",
        "\\[中文*，公式*内容\nx+y=z\\]\n中文*，重点*内容。",
        r"\(\text{中文*，重点*内容}\) 与 \[\text{中文*，重点*内容}\]。",
        r"价格 \$5；公式 \(x=5\)；中文*，重点*内容。",
        r"转义美元 \$5 与 \$10，公式 $x=15$。",
        r"双反斜杠 \\$x=1$，中文*，重点*内容。",
        "代码 `$b = $a`，中文*，重点*内容，`$c`。",
        "`中文*，重点*内容 $x$`，中文*，重点*内容。",
        "```python\nprice = '$5'\n# 中文*，重点*内容 \\(x\\)\n```\n中文*，重点*内容。",
        "```markdown\n$中文*，重点*内容$\n```\n$y$，中文*，重点*内容。",
        "空代码 `` 与 ``````，中文*，重点*内容。",
        r"混合 $x$、\(y\)、\[z\]、$$w$$、`$v`，**“结论”**成立。",
        "相邻公式 $x$$y$ 与 $$z$$$$w$$，中文*，重点*内容。",
        "公式 $x$ 后换行\r\n中文*，重点*内容。\r\n最后**“结论”**成立。",
        "原文 \x00CJK_PROTECTED_0\x00 与 `代码`，中文*，重点*内容。",
        "つまり、**関連付けは「どの表を見るか」**です。$x$",
        "**“단어”**는 `code` 옆에 있다。",
    ],
)
def test_well_formed_answers_match_old_output_byte_for_byte(content: str, language: str) -> None:
    expected = _old_repair(content, language)
    actual = repair_chinese_emphasis_for_persistence(content, language)
    assert actual.encode("utf-8") == expected.encode("utf-8")


@pytest.mark.parametrize("delimiter", ["$", "$$"])
def test_escaped_dollar_cannot_open_a_span(delimiter: str) -> None:
    content = "\\" + delimiter + "中文*，重点*内容"
    # A second, unescaped dollar in \$$ may be an opener, but has no closer.
    assert list(protected_spans(content)) == []
    assert repair_chinese_emphasis_for_persistence(content, "zh") == (
        "\\" + delimiter + "中文 *，重点* 内容"
    )


def test_escaped_price_does_not_mask_following_emphasis_or_math() -> None:
    content = r"价格 \$5，中文*，重点*内容；公式 $x+\text{价格 \$5}$。"
    assert repair_chinese_emphasis_for_persistence(content, "zh") == (
        r"价格 \$5，中文 *，重点* 内容；公式 $x+\text{价格 \$5}$。"
    )


def test_escaped_dollar_with_a_later_dollar_still_does_not_open_math() -> None:
    content = r"\$中文*，重点*内容$"
    assert list(protected_spans(content)) == []
    assert repair_chinese_emphasis_for_persistence(content, "zh") == r"\$中文 *，重点* 内容$"


def test_whitespace_preceded_dollar_terminates_inline_math_candidate() -> None:
    content = "价格 $5 或 $10，中文*，重点*内容；公式 $x$。"
    assert [content[start:end] for start, end in protected_spans(content)] == ["$x$"]
    assert (
        repair_chinese_emphasis_for_persistence(content, "zh")
        == _old_repair(content, "zh")
        == "价格 $5 或 $10，中文 *，重点* 内容；公式 $x$。"
    )


def test_randomized_protected_spans_match_old_regex() -> None:
    random = Random(653)
    alphabet = (
        "$",
        "\\",
        "(",
        ")",
        "[",
        "]",
        "`",
        "*",
        "<think>",
        "</think>",
        "a",
        "Z",
        "中",
        "文",
        " ",
        "\n",
    )
    for _ in range(5_000):
        content = "".join(random.choices(alphabet, k=random.randrange(40)))
        assert list(protected_spans(content)) == [
            match.span() for match in _old_span_matches(content, honor_dollar_escapes=True)
        ], repr(content)
        assert repair_chinese_emphasis_for_persistence(content, "zh") == _old_repair(
            content, "zh", honor_dollar_escapes=True
        ), repr(content)


@pytest.mark.parametrize(
    ("content", "spans"),
    [
        (r"$x+\$y$", [r"$x+\$y$"]),
        (r"$x\$", [r"$x\$"]),
        (r"$x\$y\$", [r"$x\$y\$"]),
        (r"$x\$y $z$", [r"$x\$", "$z$"]),
        (r"\\$x$", ["$x$"]),
        (r"\\\$x", []),
        ("$x\n中文*，重点*内容$", []),
        ("$ x $", []),
        ("$x $", []),
        ("```\n未闭合围栏\n`代码`", ["``", "`代码`"]),
        (r"\(未闭合 \[已闭合\]", [r"\[已闭合\]"]),
    ],
)
def test_delimiters_and_incomplete_spans(content: str, spans: list[str]) -> None:
    assert [content[start:end] for start, end in protected_spans(content)] == spans


DIRECTIVE = ' :eqref[式 (1)]{n="1"}'


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda n: "$" + r"\alpha" * n + DIRECTIVE, id="unclosed-dollar"),
        pytest.param(
            lambda n: "$" + r"\alpha" * n + " $" + DIRECTIVE, id="whitespace-dollar-closer"
        ),
        pytest.param(
            lambda n: "中" * (n * 3 // 5) + r"\$ \(" + r"\alpha" * n + r"\)" + DIRECTIVE,
            id="escaped-dollar-before-math",
        ),
        pytest.param(lambda n: (r"\(矩阵\alpha" + DIRECTIVE + " ") * n, id="unclosed-parentheses"),
        pytest.param(lambda n: (r"\[矩阵\alpha" + DIRECTIVE + " ") * n, id="unclosed-brackets"),
        pytest.param(lambda n: "$x " * n, id="invalid-inline-closers"),
        pytest.param(lambda n: "$" + r"x\$" * n, id="escaped-inline-closers"),
    ],
)
def test_pathological_protected_spans_scale_linearly(build) -> None:
    content = build(20_000)
    assert repair_chinese_emphasis_for_persistence(content, "zh") == content
    assert_scales_linearly(
        lambda text: repair_chinese_emphasis_for_persistence(text, "zh"), build, 20_000
    )
