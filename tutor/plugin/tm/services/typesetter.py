"""Deterministic writer-draft typography, before validation and equation numbering.

d, e and i are left as the writer and the course notation spell them.

Opaque Markdown and internal markers round-trip verbatim. Ambiguous mathematical
identifiers and prose punctuation stay unchanged; counts contain fixed rule codes.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from .math_delimiters import normalize_double_delimiters

RULES = (
    "display_end", "writer_tag", "cjk_punctuation",
    "function_name", "math_number", "prose_emphasis",
    "skipped_ambiguous",
)


@dataclass(frozen=True)
class TypesetResult:
    text: str
    counts: dict[str, int]


_OPAQUE = re.compile(
    r"(?m:^[ \t]{0,3}(?P<fence>`{3,}|~{3,})[^\n]*\n"
    r".*?(?:^[ \t]{0,3}(?P=fence)[`~]*[ \t]*(?=\n|$)|\Z))"
    r"|<!--.*?-->"
    r"|(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)"
    r"|(?m:^[ \t]*(?:>[ \t]*)?[0-9]+[.)](?=[ \t]))"
    r"|\[\[.*?\]\]|\[(?:c|eq|fig|tab):[^\]\n]*\]"
    r"|https?://[^\s<>\"`]+"
    r"|(?m:^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+\|?[ \t]*$)"
    r"|(?m:^:{2,3}[a-z]+(?:\[[^\n]*?\])?(?:\{[^\n]*?\})?|^:::[ \t]*$)"
    r"|:[a-z]+\[[^\n]*?\](?:\{[^\n]*?\})?",
    re.DOTALL,
)
_ENV = (
    r"(?:equation|align|aligned|alignat|alignedat|gather|gathered|cases|"
    r"[pbBvV]?matrix|smallmatrix|array|split|multline)\*?"
)
_MATH_TOKEN = re.compile(r"\$\$|\$|\\[\[\]()]|\\(?:begin|end)\{" + _ENV + r"\}")
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
# Link text may wrap within a paragraph (CommonMark), so any "](" makes the paragraph opaque.
_LINK = re.compile(r"\]\(")
_ASCII_WORD = re.compile(r"[A-Za-z0-9]")
_PUNCT = str.maketrans(",;:?!", "，；：？！")
_FUNCTIONS = [
    "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan",
    "sinh", "cosh", "tanh", "ln", "lg", "log", "exp", "lim", "max", "min",
    "sup", "inf", "det", "dim", "ker", "deg", "gcd", "arg",
]
_OPERATORS = ["rank", "tr", "sgn", "div", "grad", "rot"]
_FUNCTION = re.compile(
    r"(?<![\\A-Za-z0-9_])(" + "|".join(_FUNCTIONS + _OPERATORS) + r")(?![A-Za-z0-9_])"
)
_NUMBER = r"(?:[0-9]+(?:\.[0-9]+)?)"


def _escaped(text: str, start: int) -> bool:
    i = start
    while i and text[i - 1] == "\\":
        i -= 1
    return (start - i) % 2 == 1


def _group(text: str, start: int) -> tuple[str, int] | None:
    if start >= len(text) or text[start] != "{":
        return None
    depth = 1
    for i in range(start + 1, len(text)):
        if text[i] in "{}" and not _escaped(text, i):
            depth += 1 if text[i] == "{" else -1
            if depth == 0:
                return text[start + 1:i], i + 1
    return None


def _ambiguous(text: str) -> bool:
    """Reject uncertain paragraphs without guessing whether dollars are currency."""
    if _LINK.search(text):
        return True
    for line in text.splitlines():
        dollars = [m.start() for m in re.finditer(r"\$", line)]
        if any(_escaped(line, pos) for pos in dollars) or len(dollars) % 2:
            return True
        singles = [m.start() for m in re.finditer(r"\$\$|\$", line) if m[0] == "$"]
        if len(singles) % 2:
            return True
        # Writer math never pads its dollars, never holds Chinese, and never touches a word on
        # either side; any such pair is currency or a shell variable, so the paragraph is left as is.
        for open_pos, close_pos in zip(singles[::2], singles[1::2]):
            body = line[open_pos + 1:close_pos]
            if (not body or _CJK.search(body) or body[0].isspace() or body[-1].isspace()
                    or _ASCII_WORD.match(line[open_pos - 1:open_pos])
                    or _ASCII_WORD.match(line[close_pos + 1:close_pos + 2])):
                return True
    return _math_spans(text) is None


def _math_spans(text: str) -> list[tuple[int, int, int, int, bool]] | None:
    """Pair a whole paragraph before rewriting; ambiguous paragraphs are opaque."""
    spans = []
    stack: list[str] = []
    start = body_start = 0
    inline = False
    for match in _MATH_TOKEN.finditer(text):
        if _escaped(text, match.start()):
            continue
        token = match[0]
        if not stack:
            if token in (r"\]", r"\)") or token.startswith((r"\begin", r"\end")):
                return None
            start, body_start = match.start(), match.end()
            inline = token in ("$", r"\(")
        if token.startswith(r"\begin"):
            stack.append(token.replace(r"\begin", r"\end", 1))
        elif stack and token == stack[-1]:
            stack.pop()
            if not stack:
                spans.append((start, match.end(), body_start, match.start(), inline))
        elif not stack and token in ("$", "$$", r"\[", r"\("):
            stack.append({r"\[": r"\]", r"\(": r"\)"}.get(token, token))
        else:
            return None
    if stack:
        return None
    if any(not any(body_start <= match.start() < body_end
                   for _, _, body_start, body_end, _ in spans)
           for match in re.finditer(r"\\begin\b", text)
           if not _escaped(text, match.start())):
        return None
    return spans


def _plain_end(text: str, counts: dict[str, int]) -> str:
    # Space-separated runs (", , ,") go in one pass so typeset() reaches its fixed point.
    match = re.search(r"(?:[,.;，。；：]\s*)*[,.;，。；：]+(?=\s*(?:\\end\{" + _ENV + r"\}\s*)*$)",
                      text)
    if match and text[max(0, match.start() - 1):match.start()] != "\\" and ".." not in match[0]:
        counts["display_end"] += 1
        return text[:match.start()] + text[match.end():]
    return text


def _math(text: str, counts: dict[str, int], *, inline: bool,
          stash: Callable[[str, str], str]) -> str:
    def sub(rule: str, pattern: str | re.Pattern[str], replacement) -> None:
        nonlocal text

        def apply(match: re.Match[str]) -> str:
            out = replacement(match) if callable(replacement) else match.expand(replacement)
            if out != match.group():
                counts[rule] += 1
            return out

        text = re.sub(pattern, apply, text)

    # Mask complete groups before applying any typography rule, including nested braces.
    protected = re.compile(
        r"\\(?:label|ref|eqref|tag\*?|text[A-Za-z]*\*?|"
        r"math(?:rm|bf|it|sf|tt|cal|bb|frak)|mbox|operatorname\*?|boldsymbol)\s*(?=\{)"
        r"|\\(?:left|right|middle|[bB]igg?[lrm]?)\s*\.|\\[,;.]"
    )
    cursor = 0
    pieces = []
    tags = 0
    for command in protected.finditer(text):
        if command.start() < cursor or _escaped(text, command.start()):
            continue
        group = _group(text, command.end())
        if group is not None:
            end = group[1]
        elif text[command.end():command.end() + 1] == "{":
            # A malformed protected group makes the entire math body uncertain.
            return text
        else:
            end = command.end()
        pieces.append(text[cursor:command.start()])
        if re.match(r"\\tag\b", command[0]):
            tags += 1
        else:
            pieces.append(stash(text[command.start():end], "opaque"))
        cursor = end
    pieces.append(text[cursor:])
    text = "".join(pieces)
    # Commit counts only after every protected argument has been validated.
    counts["writer_tag"] += tags
    if not inline:
        text = _plain_end(text, counts)
    sub("function_name", _FUNCTION,
        lambda m: "\\" + m[1] if m[1] in _FUNCTIONS else r"\operatorname{" + m[1] + "}")
    sub("math_number", r"(?<![0-9.])\.(?=[0-9])", "0.")
    def multiply(match: re.Match[str]) -> str:
        left = re.search(r"(?<![A-Za-z0-9_.])" + _NUMBER + r"$", text[:match.start()].rstrip())
        right = re.match(_NUMBER + r"(?![A-Za-z0-9_.])", text[match.end():].lstrip())
        return r" \times " if left and right else match[0]

    sub("math_number", r"\s*(?:\*|\\cdot)\s*", multiply)
    sub("math_number", r"(?<![A-Za-z0-9_.,])([0-9]{5,})(?![0-9]|,[0-9])",
        lambda m: r"\,".join(
            [m[1][:len(m[1]) % 3]] * bool(len(m[1]) % 3)
            + [m[1][i:i + 3] for i in range(len(m[1]) % 3, len(m[1]), 3)]))
    return text


def _prose(text: str, kinds: dict[str, str], counts: dict[str, int]) -> str:
    def emphasis(match: re.Match[str]) -> str:
        counts["prose_emphasis"] += 1
        return match[1]

    # Removing an outer pair can expose nested emphasis; settle it in this pass.
    while True:
        previous = text
        text = re.sub(r"<u>(.*?)</u>", emphasis, text, flags=re.DOTALL)
        # Delimiters must be paired and not part of bold, bullets, or identifiers.
        text = re.sub(r"(?<![A-Za-z0-9*])\*(?![\s*])([^*\n]+?)(?<!\s)\*(?!\*)"
                      r"|(?<![A-Za-z0-9_])_(?![\s_])([^_\n]+?)(?<!\s)_(?![A-Za-z0-9_])",
                      lambda m: _emphasis_value(m, counts), text)
        if previous == text:
            break
    lines = text.splitlines(keepends=True)
    for n, line in enumerate(lines):
        if not _CJK.search(line):
            continue

        # Settle nested pairs from the inside out, counting each converted pair once.
        def brackets(match: re.Match[str]) -> str:
            if _CJK.search(match[1]):
                counts["cjk_punctuation"] += 1
                return "（" + match[1] + "）"
            return match[0]

        while True:
            settled = re.sub(r"\(([^()\n]*)\)", brackets, line)
            if settled == line:
                break
            line = settled
        chars = list(line)

        def inline_after_cjk(pos: int, line: str = line) -> bool:
            return kinds.get(line[pos]) == "inline" and bool(
                _CJK.search(line[:pos].rstrip(" \t")[-1:]))

        def adjacent(pos: int, direction: int, line: str = line) -> bool:
            tail = line[:pos].rstrip(" \t") if direction < 0 else line[pos + 1:].lstrip(" \t")
            if not tail:
                return False
            char = tail[-1] if direction < 0 else tail[0]
            index = len(tail) - 1 if direction < 0 else len(line) - len(tail)
            if _CJK.fullmatch(char) or inline_after_cjk(index):
                return True
            # A Latin word is contextual only when its far side touches Chinese.
            run = re.search(r"([A-Za-z][A-Za-z0-9 -]*)$", tail) if direction < 0 else re.match(
                r"[A-Za-z][A-Za-z0-9 -]*", tail)
            if run:
                other = (tail[:run.start()].rstrip(" \t") if direction < 0
                         else tail[run.end():].lstrip(" \t"))
                return bool(other and _CJK.fullmatch(other[-1] if direction < 0 else other[0]))
            return False

        for i, char in enumerate(line):
            if char == ":":
                neighbours = line[max(0, i - 1):i] + line[i + 1:i + 2]
                if ":" not in neighbours and _CJK.search(neighbours):
                    chars[i] = "："
            elif char in ",;?!":
                if adjacent(i, -1) or adjacent(i, 1):
                    chars[i] = char.translate(_PUNCT)
            elif char == "." and not (
                (i and (line[i - 1].isdigit() or line[i - 1] == "."))
                or (i + 1 < len(line) and (line[i + 1].isdigit() or line[i + 1] == "."))
            ):
                before = line[:i].rstrip(" \t")
                if not line[i + 1:].strip() and before and (
                    _CJK.fullmatch(before[-1]) or inline_after_cjk(len(before) - 1)
                ):
                    chars[i] = "。"
            if chars[i] != char:
                counts["cjk_punctuation"] += 1
        lines[n] = "".join(chars)
    return "".join(lines)


def _emphasis_value(match: re.Match[str], counts: dict[str, int]) -> str:
    counts["prose_emphasis"] += 1
    return match[1] if match[1] is not None else match[2]


def _single_pass(text: str) -> TypesetResult:
    counts = dict.fromkeys(RULES, 0)
    saved: dict[str, str] = {}
    kinds: dict[str, str] = {}
    next_code = 0xF0000

    def stash(value: str, kind: str) -> str:
        nonlocal next_code
        while chr(next_code) in text or chr(next_code) in saved:
            next_code += 1
        key = chr(next_code)
        next_code += 1
        saved[key], kinds[key] = value, kind
        return key

    def opaque(match: re.Match[str]) -> str:
        # Opaque blocks may span paragraphs; keep the classification boundaries.
        chunks = re.split(r"(\n[ \t]*\n)", match[0])
        return "".join(stash(chunk, "opaque") if i % 2 == 0 and chunk else chunk
                       for i, chunk in enumerate(chunks))

    masked = _OPAQUE.sub(opaque, text)
    paragraphs = re.split(r"(\n[ \t]*\n)", masked)
    for n in range(0, len(paragraphs), 2):
        para = paragraphs[n]
        # Inspect original bytes too: opaque markers must not hide link syntax.
        original = "".join(saved.get(char, char) for char in para)
        spans = None if _ambiguous(original) else _math_spans(para)
        if spans is None:
            counts["skipped_ambiguous"] += 1
            paragraphs[n] = stash(para, "opaque")
            continue
        pieces = []
        cursor = 0
        for start, end, body_start, body_end, inline in spans:
            pieces.append(para[cursor:start])
            value = (para[start:body_start]
                     + _math(para[body_start:body_end], counts, inline=inline, stash=stash)
                     + para[body_end:end])
            pieces.append(stash(value, "inline" if inline else "display"))
            cursor = end
        pieces.append(para[cursor:])
        paragraphs[n] = "".join(pieces)
    masked = "".join(paragraphs)
    masked = re.sub(r"\\[\\`*_{}<>#!|.,;:?]", lambda m: stash(m[0], "opaque"), masked)

    def display_end(match: re.Match[str]) -> str:
        if kinds.get(masked[match.start() - 1:match.start()]) == "display":
            return _plain_end(match[0], counts)
        return match[0]

    masked = re.sub(r"[,.;，。；：]+", display_end, masked)
    before_prose = _prose(masked, kinds, counts)
    # Nested masks (upright commands inside math) are restored after their parent.
    for key, value in reversed(saved.items()):
        before_prose = before_prose.replace(key, value)
    return TypesetResult(before_prose, counts)


def typeset(text: str) -> TypesetResult:
    """Apply up to four passes until stable; counts include skipped paragraphs."""
    text, _ = normalize_double_delimiters(text)
    counts = dict.fromkeys(RULES, 0)
    for _ in range(4):
        result = _single_pass(text)
        for rule, count in result.counts.items():
            counts[rule] += count
        if result.text == text:
            break
        text = result.text
    return TypesetResult(text, counts)
