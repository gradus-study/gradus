# MIT-licensed project file (not derived from DeepTutor sources).
"""Code and formulas set aside while the text around them is read as Markdown.

A formula is full of characters that Markdown takes for itself: ``_``, ``*``, ``\\\\`` and, inside
a table, ``|``.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

_FENCE = re.compile(
    r"^(?P<lead>[ \t>]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*)(?P<fence>`{3,}|~{3,})[^\n]*\n"
    r"(?:.*?\n)??[ \t>]*(?P=fence)[`~]*[ \t]*(?=\n|\Z)"
    r"|^[ \t>]*(?:`{3,}|~{3,})[^\n]*(?:\n.*)?\Z",
    re.MULTILINE | re.DOTALL,
)
_CODE = re.compile(r"(?<![`\\])(`+)(?!`)(?:(?!\n[ \t]*\n).)*?(?<!`)\1(?!`)", re.DOTALL)
#: Where a formula, or an address with dollar signs of its own, may begin.
_MARK = re.compile(r"\\.|\$\$|\$|\]\(|<(?=[A-Za-z][\w+.-]*:)|https?://", re.DOTALL)
_DISPLAY_END = re.compile(r"(?<!\\)\$\$")
_BRACKET_END = re.compile(r"(?<!\\)\\\]")
_PAREN_END = re.compile(r"(?<!\\)\\\)")
_SINGLE = re.compile(r"\$((?:[^$\\\n]|\\[^\n]|\n(?![ \t]*\n))+)\$(?!\$)")
_ADDRESS = {
    "](": re.compile(
        r"\]\([ \t]*(?:<[^<>\n]*>|[^\s()<>]*(?:\([^\s()<>]*\)[^\s()<>]*)*)(?=[ \t]*[)\"'(])"
    ),
    "<": re.compile(r"<[^\s<>]*>"),
    "https": re.compile(r"https?://[^\s<>\"'`\u2e80-\uffff]+"),
}
#: Longer text between ``\[`` and ``\]`` is prose with escaped brackets.
_BRACKET_CHARS = 5000
_LATEX = re.compile(r"\\[A-Za-z]+|[\^_]|\\\\")
_HAN = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af，。、；：？！（）《》「」【】…—]")
_OPERATOR = re.compile(r"[=+\-*/<>]")
_COMMAND = re.compile(r"\\[A-Za-z]")
_AMOUNT = re.compile(r"\s?[-−]?\.?\d|(?:US|HK|NT|NZ|AU|CA|SG)(?![A-Za-z])")
#: The end of text that a second price follows: ``5-``, ``10,``, ``5 or``.
_UNFINISHED = re.compile(
    r"[-–—~,.;:/+*=<>(&，、；：。]$|\S\s+$|[\s,;](?:to|or|at|on|is|as|of|by|an|if|vs|up|US|HK|NT|NZ)$"
)
_PROSE = re.compile(r"[,，。；;、]|^\s?[\d.,]+\s*[/／]\s*[\u4e00-\u9fff]")
_FUNCTIONS = frozenset(
    "sin cos tan cot sec csc log exp lim max min sup inf det dim gcd lcm mod arg".split()
)
_KEY = re.compile("\ue000([\ue010-\ue01f]+)\ue001")


@dataclass(frozen=True, slots=True)
class Span:
    source: str
    #: The formula without its delimiters; None for code.
    math: str | None = None
    display: bool = False
    #: Whether its dollar signs may be those of prices after all.
    doubtful: bool = False


class Spans:
    def __init__(self, content: str) -> None:
        self._spans: list[Span] = []
        # The markers must be ours alone.
        text = re.sub("[\ue000\ue001\ue010-\ue01f]", "\ufffd", content)
        text = _FENCE.sub(lambda match: self._keep(Span(match[0])), text)
        text = _CODE.sub(lambda match: self._keep(Span(match[0])), text)
        self.text = self._without_formulas(text)

    def _keep(self, span: Span) -> str:
        self._spans.append(span)
        digits = "".join(chr(0xE010 + int(digit, 16)) for digit in f"{len(self._spans) - 1:x}")
        return f"\ue000{digits}\ue001"

    def _without_formulas(self, text: str) -> str:
        """One pass from left to right, so that a mark without its partner costs nothing."""
        parts: list[str] = []
        copied = at = 0
        ends: dict[re.Pattern[str], int] = {}

        def end_of(closing: re.Pattern[str], start: int) -> int:
            if ends.get(closing, -1) < start:
                found = closing.search(text, start)
                ends[closing] = found.start() if found else len(text)
            return ends[closing]

        while mark := _MARK.search(text, at):
            start, kind = mark.start(), mark[0]
            at = mark.end()
            body, end, doubtful = "", 0, False
            if kind == "$":
                # The first partner decides, as on the page; text in between is not a formula.
                single = _SINGLE.match(text, start)
                if single and _is_math(single[1], after := text[single.end() : single.end() + 3]):
                    body, end = single[1], single.end()
                    doubtful = _between_prices(body, after)
            elif kind in {"$$", r"\[", r"\("}:
                closing = {"$$": _DISPLAY_END, r"\[": _BRACKET_END, r"\(": _PAREN_END}[kind]
                close = end_of(closing, at + 1)
                if close < len(text) and (kind != r"\[" or close - at <= _BRACKET_CHARS):
                    body, end = text[at:close], close + 2
                    if kind == r"\[" and not _is_displayed(body):
                        body = ""
            elif kind[0] != "\\" and (
                address := _ADDRESS[kind if kind in _ADDRESS else "https"].match(text, start)
            ):
                at = address.end()
            if not body.strip():
                continue
            line = text[text.rfind("\n", 0, start) + 1 : start]
            if ">" in line and not line.strip(" \t>"):
                # Inside a quotation each line of the formula has the quotation's own mark.
                body = re.sub(r"\n[ \t]*>[ \t]?", "\n", body)
            display = kind in {"$$", r"\["}
            parts += [
                text[copied:start],
                self._keep(Span(text[start:end], self.restore(body).strip(), display, doubtful)),
            ]
            copied = at = end
        return "".join([*parts, text[copied:]])

    def restore(self, text: str) -> str:
        while _KEY.search(text):
            text = _KEY.sub(lambda match: self._at(match[1]).source, text)
        return text

    def _at(self, digits: str) -> Span:
        return self._spans[int("".join(f"{ord(char) - 0xE010:x}" for char in digits), 16)]

    def split(self, text: str) -> list[str | Span]:
        """Text and formulas in order; code comes back as the text it was."""
        parts: list[str | Span] = []
        at = 0
        for match in _KEY.finditer(text):
            span = self._at(match[1])
            parts += [text[at : match.start()], span if span.math is not None else span.source]
            at = match.end()
        parts.append(text[at:])
        return [part for part in parts if part != ""]

    def restore_code(self, text: str) -> str:
        """Put code back for the Markdown reader and leave the formulas out of its sight."""
        return _KEY.sub(
            lambda match: (
                match[0] if (span := self._at(match[1])).math is not None else span.source
            ),
            text,
        )


def _between_prices(body: str, after: str) -> bool:
    """Whether the dollar signs around ``body`` are those of two prices.

    Only text that begins with a number or a currency can be, and a LaTeX command settles that it is not.
    ``after`` is the text behind the second dollar sign.
    """
    if not _AMOUNT.match(body) or _COMMAND.search(body):
        return False
    # "US$5, HK$6": both signs stand in front of a number. "$ 5 $ 6" does so with spaces.
    if re.match(r"\s?\.?\d" if body[0].isspace() else r"\.?\d", after):
        return True
    if _UNFINISHED.search(body) and not (body[0].isspace() and body[-1].isspace()):
        return True
    depth = 0
    for char in body:
        depth += (char in "([{") - (char in ")]}")
        if depth < 0:
            return True
    return depth > 0 or bool(_HAN.search(body) and _PROSE.search(body))


def _is_math(body: str, after: str = "") -> bool:
    """Whether the text between two dollar signs is a formula and not text between two prices.

    The rules of ``plausibleMathBody`` in ``web/lib/latex-normalize.ts``, and stricter on prices:
    what is wrongly read as a formula loses its dollar signs, and nobody can tell from the file.
    """
    value = body.strip()
    if not value or "\ue000" in value or _between_prices(body, after):
        return False
    tight = body == value
    if "\n" in value:
        return tight and "|" not in value and bool(_LATEX.search(value))
    if len(value) > 400:
        return False
    if not value.endswith("，"):
        value = value.replace("，", ",")
    if _LATEX.search(value):
        return True
    if len(value) > 60:
        return False
    if _HAN.search(value):
        return tight and len(value) <= 40 and bool(_OPERATOR.search(value))
    return all(word.lower() in _FUNCTIONS for word in re.findall(r"[A-Za-z]{3,}", value))


def _is_displayed(body: str) -> bool:
    r"""``\[1\]`` is an escaped bracket in prose, not a formula."""
    if _LATEX.search(body):
        return True
    return _is_math(body.strip()) and bool(
        _OPERATOR.search(body) and re.search(r"[A-Za-z0-9]", body) and not _HAN.search(body)
    )


__all__ = ["Span", "Spans"]
