"""Deterministic serialization and prose normalization for tm.presentation.v2.

Code spans, code fences and directive metadata are opaque. Normalization runs
before assembly for table parsing, and after assembly for the emitted body.
"""

from __future__ import annotations

from collections.abc import Callable
import html
import re

from .math_delimiters import normalize_double_delimiters, open_math_delimiters

_INLINE_MATH = r"(?<![\\$])\$(?!\$)(?:\\.|[^$\\\n])+(?<!\\)\$"
_CITE_DIRECTIVE = re.compile(
    r'(?<![:\\]):cite\[(?P<label>[1-9]\d*(?:,[1-9]\d*)*)\]'
    r'(?:\{loc="(?P<loc>[^"\n]*)"\})?(?!\{)'
)


def closing_delimiters(text: str) -> str:
    """What ends a code block or display formula ``text`` stops in, or ``""``.

    Text added after an open one would be shown as code or inside the formula. A display opener
    in an earlier paragraph holds nothing back: only ``$$`` at a line start runs past blank lines.
    """
    mark = indent = ""  # of the open block: its backticks, tildes or dollars, and what stands before them
    paragraph: list[str] = []
    for line in text.splitlines():
        lead, words = re.match(r"([ \t>]*)(.*?)\s*$", line).groups()
        if mark and len(indent) > 1 and not lead and words and words != mark:
            mark = ""  # back at the margin: the list item that held the block has ended
        if mark == "$$":
            # As the web page reads it: a closer that hugs its formula counts in the same paragraph.
            if words == "$$" or (paragraph and words.endswith("$$") and words.count("$$") == 1):
                mark, paragraph = "", []
                continue
        elif mark:
            if words.startswith(mark) and not words.strip(mark[0]):
                mark, paragraph = "", []
            continue
        else:
            items, opened, rest = re.match(
                r"((?:(?:[-+*]|\d{1,9}[.)]) +)*)(`{3,}(?!.*`)|~{3,}|\$\$)?(.*)", words).groups()
            if opened and not (opened == "$$" and "$$" in rest):
                mark, indent = opened, lead + " " * len(items)
        if words:
            paragraph.append(line)
        else:
            paragraph = []
    if mark:
        return "\n" + indent + mark
    last = "\n".join(paragraph)
    openers = [last[start:end] for start, end in open_math_delimiters(last)]
    return next(({"$$": "$$", "\\[": "\\]"}[one] for one in reversed(openers) if one in ("$$", "\\[")), "")


def label_text(value: object) -> str:
    """``value`` as the label of a directive, which ends at the first ``]`` without a ``[``."""
    text = str(value or "").replace("\n", " ").replace("\r", " ")
    # LaTeX commands inside label math must retain their original backslashes.
    return "".join(_balanced(part) if i % 2 else _escaped(part)
                   for i, part in enumerate(re.split(r"(\$(?:\\.|[^$\n])+\$)", text)))


def _escaped(prose: str) -> str:
    """Prose without markup. A colon before a word would start a directive; the page reads a web
    address as a link before that, and would show the backslash."""
    return re.sub(r"(?P<url>https?://\S+)|[\\`*_[\]<>]|:(?=\w)",
                  lambda m: re.sub(r"([\\`*[\]<>])", r"\\\1", m[0]) if m["url"] else "\\" + m[0], prose)


def _balanced(math: str) -> str:
    """A formula with commands for the brackets that have no partner, as in ``[0,1)``."""
    tokens = re.findall(r"\\.|[^\\]|\\", math)
    alone: list[int] = []
    for i, token in enumerate(tokens):
        if token == "]" and alone and tokens[alone[-1]] == "[":
            alone.pop()
        elif token in ("[", "]"):
            alone.append(i)
    for i in alone:
        tokens[i] = r"\lbrack" if tokens[i] == "[" else r"\rbrack"
        if tokens[i + 1][0].isalpha():
            tokens[i] += " "
    return "".join(tokens)


def attributes(**values: object) -> str:
    return "{" + " ".join(
        f'{name}="{html.escape(str(value), quote=True)}"'
        for name, value in values.items() if value is not None and value != ""
    ) + "}"


def directive(name: str, text: object, *, level: int = 1, **values: object) -> str:
    return ":" * level + name + "[" + label_text(text) + "]" + (
        attributes(**values) if values else "")


def answer_english(language: str = "", text: str = "") -> bool:
    if str(language or "").strip():
        return str(language).strip().lower().startswith("en")
    # Source captions and table cells must not decide the turn's language.
    prose = "\n".join(line for line in text.splitlines()
                      if not line.startswith(("::", "|", "![")))
    return not re.search(r"[\u3400-\u9fff]", prose) and bool(re.search(r"[A-Za-z]", prose))


def localize_locator(text: str, english: bool) -> str:
    if english:
        text = re.sub(r"第\s*(\d+(?:\s*[-–]\s*\d+)?)\s*页", r"p. \1", text)
        text = re.sub(r"(?:原书|附|示意)?图\s*(\d[\w.\-–]*)", r"Figure \1", text)
        text = re.sub(r"(?:原书|续)?表\s*(\d[\w.\-–]*)", r"Table \1", text)
        text = re.sub(r"第\s*(\d+)\s*章", r"Chapter \1", text)
    return text


def _protected(text: str, *, directives: bool = True,
               merge_citations: bool = False) -> tuple[str, Callable[[str], str]]:
    saved: list[str] = []

    def mask(match: re.Match) -> str:
        saved.append(match.group(0))
        return f"\x02P{len(saved) - 1}\x03"

    # A fence's closer must use the opening character and at least its length.
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        opening = re.match(r"^ {0,3}(`{3,}|~{3,})", lines[i])
        if not opening:
            out.append(lines[i])
            i += 1
            continue
        fence = opening.group(1)
        if fence[0] == "`" and "`" in lines[i][opening.end():]:
            out.append(lines[i])
            i += 1
            continue
        end = i + 1
        while end < len(lines):
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*", lines[end]):
                end += 1
                break
            end += 1
        saved.append("\n".join(lines[i:end]))
        out.append(f"\x02P{len(saved) - 1}\x03")
        i = end
    text = "\n".join(out)

    def inline_blocks(chunk: str) -> list[str]:
        # Inline parsing follows block parsing: matching backticks in different
        # list items, headings or paragraphs cannot delimit one code span.
        starts_block = re.compile(
            r"^ {0,3}(?:#{1,6}(?:[ \t]+|$)|"
            r"(?:\*[ \t]*){3,}$|(?:-[ \t]*){3,}$|(?:_[ \t]*){3,}$|"
            r"(?:=+|-+)[ \t]*$|<!--|<\?|<![A-Z]|<!\[CDATA\[)"
        )
        list_item = re.compile(r"^(?P<indent> *)(?P<marker>[-+*]|\d{1,9}[.)])(?:[ \t]+|$)")
        single_line = re.compile(
            r"^ {0,3}(?:#{1,6}(?:[ \t]+|$)|(?:\*[ \t]*){3,}$|"
            r"(?:-[ \t]*){3,}$|(?:_[ \t]*){3,}$|(?:=+|-+)[ \t]*$)"
        )
        blocks: list[str] = []
        current: list[str] = []
        previous_quote = 0
        previous_single = False
        list_indent: int | None = None
        for line in chunk.splitlines(keepends=True):
            quote = re.match(r"^(?: {0,3}>[ \t]?)*", line)[0]
            quote_depth = quote.count(">")
            content = line[len(quote):].rstrip("\r\n")
            item = list_item.match(content)
            # A sibling/outdented item ends the item's paragraph; an indented
            # ordered marker can interrupt it only when its start number is 1.
            new_item = bool(item and ((list_indent is not None
                                      and len(item["indent"]) <= list_indent) or (
                len(item["indent"]) <= 3 and (not current or item["marker"] in {
                    "-", "+", "*", "1.", "1)"}))))
            if current and (starts_block.match(content) or previous_single
                            or quote_depth > previous_quote or new_item
                            or not content.strip()):
                blocks.append("".join(current))
                current = []
            current.append(line)
            previous_quote = max(previous_quote, quote_depth)
            if new_item:
                list_indent = len(item["indent"])
                content = content[item.end():]
            previous_single = not content.strip() or bool(single_line.match(content))
        blocks.append("".join(current))
        return blocks

    def code_spans(chunk: str) -> str:
        pieces: list[str] = []
        cursor = 0
        for opening in re.finditer(r"\\[\\`]|(?P<ticks>`+)", chunk):
            if opening.start() < cursor or not opening["ticks"]:
                continue
            closing = re.search(r"(?<!`)" + re.escape(opening["ticks"]) + r"(?!`)",
                                chunk[opening.end():])
            if closing is None:
                continue
            end = opening.end() + closing.end()
            pieces.append(chunk[cursor:opening.start()])
            saved.append(chunk[opening.start():end])
            pieces.append(f"\x02P{len(saved) - 1}\x03")
            cursor = end
        return "".join(pieces) + chunk[cursor:]

    text = "".join(
        chunk if index % 2 else "".join(code_spans(block) for block in inline_blocks(chunk))
        for index, chunk in enumerate(re.split(r"(\x02P\d+\x03|\n[ \t]*\n)", text))
    )
    # Protect complete directive openers, including inline labels and attributes.
    if directives:
        directive_re = re.compile(
            r':{1,}[A-Za-z][\w-]*(?=[\[{])(?:\[(?:\\.|[^\]\\\n])*\])?'
            r'(?:\{(?:"[^"\n]*"|\'[^\'\n]*\'|[^}\n])*\})?')
        if merge_citations:
            text = directive_re.sub(
                lambda m: m[0] if _CITE_DIRECTIVE.fullmatch(m[0]) else mask(m), text)
            text = _merge_adjacent_citations(text)
        text = directive_re.sub(mask, text)

    def restore(value: str) -> str:
        for index in range(len(saved) - 1, -1, -1):
            value = value.replace(f"\x02P{index}\x03", saved[index])
        return value

    return text, restore


def _math_punctuation(math: str) -> str:
    # Text in a formula is still prose; its punctuation is intentional.
    parts = re.split(r"(\\text\s*\{[^{}]*\})", math)
    return "".join(part if part.startswith(r"\text") else part.replace("，", ",")
                   for part in parts)


def _merge_adjacent_citations(text: str) -> str:
    """Collapse duplicate source+locator directives in a whitespace-only run."""
    pieces: list[str] = []
    seen: set[tuple[str, str]] = set()
    cursor = 0
    for match in _CITE_DIRECTIVE.finditer(text):
        gap = text[cursor:match.start()]
        if gap and not gap.isspace():
            seen.clear()
        key = match["label"], html.unescape(match["loc"] or "")
        if key not in seen:
            pieces.append(gap + match[0])
            seen.add(key)
        cursor = match.end()
    pieces.append(text[cursor:])
    return "".join(pieces)


def normalize(text: str, *, headings: bool = True) -> str:
    text, restore = _protected((text or "").replace("\r\n", "\n").replace("\r", "\n"),
                               merge_citations=True)
    text, _ = normalize_double_delimiters(text, dollars=True)
    text = re.sub(r"(?<!\\)\$\$(.*?)(?<!\\)\$\$", lambda m: "\n\n$$\n" + _math_punctuation(m[1]).strip() + "\n$$\n\n", text, flags=re.DOTALL)
    text = re.sub(_INLINE_MATH, lambda m: _math_punctuation(m[0]), text)
    lines = text.split("\n")
    heading_re = re.compile(r"^( {0,3})(#{1,6})(?!#)[ \t]*(\S.*?)[ \t]*$")
    levels = sorted({len(m[2]) for line in lines if (m := heading_re.match(line))})
    for i, line in enumerate(lines):
        match = heading_re.match(line)
        if match and headings:
            depth = min(levels.index(len(match[2])) + 1, 2)
            title = re.sub(r"[ \t]+#+[ \t]*$", "", match[3])
            line = "#" * depth + " " + title
        if "|" in line:
            # GFM splits pipes before parsing math. A separating space prevents
            # an adjacent variable from extending the LaTeX command name.
            line = re.sub(_INLINE_MATH, lambda m: re.sub(
                r"(?<!\\)\|", lambda p: r"\vert " if p.end() < len(m[0]) and m[0][p.end()].isalpha() else r"\vert", m[0]), line)
        lines[i] = line.rstrip(" \t")
    def cells(line):
        return re.split(r"(?<!\\)\|", line.strip().strip("|"))

    for i in range(1, len(lines)):
        specs = cells(lines[i])
        if "|" not in lines[i] or not all(re.fullmatch(r"\s*:?-+:?\s*", cell) for cell in specs):
            continue
        header = cells(lines[i - 1])
        if len(specs) != len(header):
            lines[i] = "|" + "|".join(specs[n].strip() if n < len(specs) else "---"
                                       for n in range(len(header))) + "|"
    return restore(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n"))


def localize_notes(text: str, english: bool) -> str:
    text, restore = _protected(text, directives=False)
    def replace(match: re.Match) -> str:
        note = html.unescape(match[1])
        if english:
            note = localize_locator(note, True)
            note = note.replace("（资料来源：文献", "(Source: reference ").replace("（资料来源：", "(Source: ")
            note = note.replace("，", ", ").replace("）", ")")
        else:
            note = re.sub(r"\(?Reprinted from |\(?From |\(?Reproduced from (?:reference |Ref\. )", "（资料来源：文献", note)
            note = re.sub(r",\s*p\.\s*(\d+)", r"，第 \1 页", note)
            note = re.sub(r"\b(?:Fig(?:ure)?\.?|Table)\s+(\d)",
                          lambda m: ("表 " if m[0].startswith("Table") else "图 ") + m[1], note)
            note = re.sub(r"\.\)?$", "）", note)
        return 'note="' + html.escape(note, quote=True) + '"'

    text = re.sub(r"(?m)^:{2,3}(?:figure|table)\[[^\n]*$",
                  lambda m: re.sub(r'note="([^"\n]*)"', replace, m[0]), text)
    return restore(text)
