"""Compatibility and latency regressions for thinking tag cleanup."""

from random import Random
import re

import pytest

from deeptutor.services.llm.utils import clean_thinking_tags
from tests._support.timing import assert_scales_linearly


def _old_clean(content: str) -> str:
    # Reference implementation for small compatibility fixtures only.
    closed_pattern = re.compile(
        r"`?<\s*(?P<tag>think(?:ing)?)\b[^>]*>`?.*?`?<\s*/\s*(?P=tag)\s*>`?",
        re.DOTALL | re.IGNORECASE,
    )
    cleaned = closed_pattern.sub("", content)
    cleaned = re.sub(
        r"`?<\s*think(?:ing)?\b[^>]*>`?.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE
    )
    return re.sub(r"`?<\s*/\s*think(?:ing)?\s*>`?", "", cleaned, flags=re.IGNORECASE).strip()


@pytest.mark.parametrize(
    "content",
    [
        "",
        "  中文*，重点*内容，公式 $x^2$。\n",
        "Hello <think>ignore</think> World",
        '<thinking duration="2s">推理\n过程</thinking>中文**“结论”**成立。',
        "`<think>`推理`</think>`答案",
        "< THINK >推理< / ThInK >答案",
        "<ThİnK>推理</think>答案",
        "前言<think>一</think>中间<thinking>二</thinking>结论",
        "<think>外层<think>内层</think>外层结尾</think>答案",
        "<think>外层<thinking>内层</thinking>外层结尾</think>答案",
        "答案\n<thinking>被中断的推理",
        "答案</think>结束</thinking>",
        "  <thinker>保留</thinker>与<thinkingness>保留</thinkingness>  ",
        '```python\nprint("$x")\n```\n<think>推理</think>中文*，重点*内容。',
        "公式 $x$<think>先算 $y$</think>，价格 \\$5。",
        "<think></think><thinking></thinking>答案",
        "<think>未闭合<thinking>闭合别名</thinking>仍不公开",
        "<think 属性缺少结束符" * 3,
        "<think <thinking>不同别名</thinking>答案",
        "<thi<think>推理</think>nk>删除后拼成的推理",
    ],
)
def test_thinking_cleanup_matches_old_output_byte_for_byte(content: str) -> None:
    assert clean_thinking_tags(content).encode("utf-8") == _old_clean(content).encode("utf-8")


@pytest.mark.parametrize(
    "content",
    [
        "<think></think>`<think></think>answer",
        "<thınk>reason</think>more reason</thınk>answer",
    ],
)
def test_review_thinking_regressions(content: str) -> None:
    assert clean_thinking_tags(content) == _old_clean(content) == "answer"


@pytest.mark.parametrize("tag", ["think", "thınk", "thinking", "thınking", "thinkıng", "thınkıng"])
@pytest.mark.parametrize(
    "closer", ["think", "thınk", "thinking", "thınking", "thinkıng", "thınkıng"]
)
def test_unicode_backreference_classes_match_old_regex(tag: str, closer: str) -> None:
    content = f"<{tag}>reason</{closer}>more reason</{tag}>answer"
    assert clean_thinking_tags(content) == _old_clean(content)


def test_randomized_thinking_cleanup_matches_old_regex() -> None:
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
        "<thinking>",
        "</thinking>",
        "<thınk>",
        "</thınk>",
        "<ThİnK>",
        "a",
        "Z",
        "中",
        "文",
        " ",
        "\n",
    )
    for _ in range(5_000):
        content = "".join(random.choices(alphabet, k=random.randrange(40)))
        assert clean_thinking_tags(content) == _old_clean(content), repr(content)


@pytest.mark.parametrize("n", [5_000, 20_000])
@pytest.mark.parametrize(
    "opener",
    [
        "<think>中文矩阵 ",
        '<thinking duration="2s">中文矩阵 ',
        "<think>中文<thinking>矩阵 ",
        "<think 未结束属性 ",
        "< / think 未结束关闭标记 ",
        "<thınk>中文<thınking>矩阵<thinkıng>推理<thınkıng> ",
    ],
)
def test_unclosed_thinking_tags_scale_linearly(opener: str, n: int) -> None:
    def build(count: int) -> str:
        return "可见答案\n" + opener * count

    content = build(n)
    assert clean_thinking_tags(content) == ("可见答案" if ">" in opener else content.strip())
    assert_scales_linearly(clean_thinking_tags, build, n)
