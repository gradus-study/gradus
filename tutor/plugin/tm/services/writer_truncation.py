"""Decide whether a writer draft call returned only part of its body.

A channel can end the answer's text mid-sentence while the response still completes.
Endings, refusals, unknown output channels and missing billed answer text are checked
before delivery. An open ending alone is advisory after one retry; other signals fail closed.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .math_delimiters import open_math_delimiters

# Gateway codes (after the ``stream_truncated: `` / ``content_filtered: `` prefix) whose
# partial body the writer retries once before its degraded path.
GATE_SIGNALS = frozenset({"nontext_after_text", "deltas_after_done", "unfinished_part",
                          "refusal", "low_visible_ratio", "open_ending"})

# This catches severe loss only: corrected staging answer-token ratios span 0.73-2.31
# for healthy calls, and even a truncated call reached 1.78. Endings cover partial loss.
MIN_VISIBLE_CHARS_PER_TOKEN = 0.5
# Short answers give noisy ratios, so require enough answer tokens to judge loss.
MIN_ANSWER_TOKENS_FOR_RATIO = 200

_PARAGRAPH_BREAK = re.compile(r"\r?\n[ \t]*\r?\n")
_STRUCTURAL_ENDING = re.compile(
    r"^(?:#{1,6}(?:\s|$)|[-+*]\s+|\d{1,9}[.)]\s+|>|\||`{3,}|~{3,}|:::"
    r"|\[(?:\d+|\^[^\]]+)\]|【\d+】|\\{1,2}end\{[^}]+\}"
    r"|https?://\S+$|\\{1,2}\[|\$\$)")
_CITATION_ENDING = re.compile(r"(?:\[\d+\]|\[\^[^\]]+\]|【\d+】)$")
_PROSE_ENDING = re.compile(
    r"[A-Za-z0-9\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    r"\U00020000-\U0002ee5f\U0002f800-\U0002fa1f\U00030000-\U000323af]$")


_DOLLAR = re.compile(r"(?<!\\)\$(\S?)")
_CODE_SPAN = re.compile(r"`[^`\n]*`")
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})", re.M)

OPEN_ENDING_MIN_CHARS = 200


def open_ending_signal(text: str) -> str | None:
    """Check math in the last paragraph, then only its last line for unfinished prose."""
    draft = str(text or "").strip()
    # The rule was validated on bodies of 200+ characters; shorter drafts are left to the
    # ratio check, which already catches a gross loss.
    if len(draft) < OPEN_ENDING_MIN_CHARS:
        return None
    paragraph = _PARAGRAPH_BREAK.split(draft)[-1].strip()
    # Single dollars need a Pandoc-style closer; an isolated currency sign is not math.
    last_line = paragraph.splitlines()[-1].strip()
    open_math = open_math_delimiters(paragraph)
    # The ending check answers whether the draft was cut off, not
    # whether its math is well formed. A completed sentence
    # ending in punctuation after an unclosed single-dollar span is still a
    # complete ending (for example, ``代入 $x+y。``); keep display and
    # backslash-delimited open math as truncation signals.
    if open_math and not (
        all(paragraph[start:end] == "$" for start, end in open_math)
        and last_line.endswith(("。", "！", "？", ".", "!", "?", "；", ";"))
    ):
        return "open_ending"
    if (_STRUCTURAL_ENDING.match(last_line)
            or _CITATION_ENDING.search(last_line)
            or last_line.endswith(("`", "$", r"\]"))
            or re.fullmatch(r"(?:[-*_][ \t]*){3,}", last_line)):
        return None
    return "open_ending" if _PROSE_ENDING.search(last_line) else None


def stops_midway(text: str) -> bool:
    """Whether an ``open_ending`` draft visibly stops inside a formula or a code block."""
    draft = str(text or "").strip()
    paragraph = _PARAGRAPH_BREAK.split(draft)[-1]
    if (open_math_delimiters(paragraph)
            or any(draft[start:end] != "$" for start, end in open_math_delimiters(draft))):
        return True
    # The scanner leaves an unpaired ``$x + y`` alone, as it may be prose; at the end of a draft
    # that already looks cut off it is a formula. ``$5`` stays an amount.
    dollars = _DOLLAR.findall(_CODE_SPAN.sub("", paragraph))
    if len(dollars) % 2 and not dollars[-1].isdigit():
        return True
    fence = ""
    for mark in _FENCE.findall(draft):
        if not fence:
            fence = mark
        elif mark.startswith(fence):
            fence = ""
    return bool(fence)


def ratio_skip_reason(usage: Mapping[str, Any] | None,
                      fields: Mapping[str, Any]) -> str | None:
    """Only reasoning with actual content can hide an unknown answer-token count."""
    if not usage:
        return None
    try:
        reasoning = int(usage.get("reasoning_tokens") or 0)
        has_content = (int(fields.get("reasoning_text_chars") or 0) > 0
                       or int(fields.get("final_output_reasoning_chars") or 0) > 0
                       or fields.get("reasoning_encrypted")
                       or fields.get("final_output_reasoning_encrypted"))
        if reasoning <= 0 and has_content:
            return "reasoning_content_without_token_count"
    except (TypeError, ValueError, OverflowError):
        return None
    return None


def gateway_signal(werr: Any) -> str | None:
    """The truncation code a gateway error carries, or None for other errors."""
    err = str(werr or "")
    if err.startswith("stream_truncated"):
        return err.partition(":")[2].strip() or "stream_truncated"
    if err == "content_filtered: refusal":
        return "refusal"
    return None


def ratio_signal(usage: Mapping[str, Any] | None, fields: Mapping[str, Any]) -> str | None:
    """``low_visible_ratio`` when far fewer chars arrived than the answer tokens billed.

    Reasoning content with no positive token count makes answer tokens unknown;
    an empty reasoning item does not hide any answer tokens.
    """
    try:
        if not usage:
            return None
        reasoning = int(usage.get("reasoning_tokens") or 0)
        if ratio_skip_reason(usage, fields):
            return None
        answer_tokens = int(usage.get("completion_tokens") or 0) - max(0, reasoning)
        if answer_tokens < MIN_ANSWER_TOKENS_FOR_RATIO:
            return None
        visible = int(fields.get("visible_output_chars") or 0)
        if visible < MIN_VISIBLE_CHARS_PER_TOKEN * answer_tokens:
            return "low_visible_ratio"
    except (TypeError, ValueError, OverflowError):
        return None
    return None
