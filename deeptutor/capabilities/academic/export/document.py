# MIT-licensed project file (not derived from DeepTutor sources).
"""A Word document from Markdown.

Runs in a process of its own (see ``tool.py``): lxml would switch the lock of the free-threaded
interpreter back on for the whole server, and a huge text must not take the server's memory.
What Word cannot show the way the source says stays readable in place and is reported.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from functools import cache
from html import unescape
from io import BytesIO
import re
import subprocess
from typing import Any, Literal
import unicodedata
from urllib.parse import unquote

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock, paragraph, reference
from markdown_it.rules_core import StateCore
from markdown_it.rules_inline import StateInline
from markdown_it.token import Token

from deeptutor.capabilities.academic.export.answer_text import answer_markdown
from deeptutor.capabilities.academic.export.latex_omml import UnsupportedFormula, convert
from deeptutor.capabilities.academic.export.naming import opening_phrase, says_enough
from deeptutor.capabilities.academic.export.spans import Span, Spans

_MATH_NS = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
_MATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")
_CJK = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef\U00020000-\U0003ffff]")
_HAN = re.compile(r"[\u4e00-\u9fff]")
#: Only names with values, and lists below a name: two rules around prose look the same otherwise.
_FRONT_MATTER = re.compile(
    r"\A---[ \t]*\n("
    r"(?:[A-Za-z][\w-]*:(?:[ \t][^\n]*)?\n(?:[ \t]+[^\n]*\n|-[ \t][^\n]*\n)*)+"
    r")(?:---|\.\.\.)[ \t]*(?:\n|\Z)"
)
_FOLLOWED = re.compile(r"https?://|mailto:", re.IGNORECASE)
_NOT_AN_ADDRESS = re.compile(r"#|\s*(?:javascript|vbscript|data):", re.IGNORECASE)
#: Alternative text that is a caption, in answers that write figures as plain Markdown pictures.
_CAPTION = re.compile(r"^(?:图|表|Figure|Fig\.|Table)\s*\d", re.IGNORECASE)
_TAG = re.compile(r"<(/?)([A-Za-z][\w-]*)((?:[^<>\"']|\"[^\"]*\"|'[^']*')*)>")
_ATTRIBUTE = re.compile(r"([A-Za-z][\w-]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'>]+))")
#: Tags about looks and layout, unless ``_is_type``. Any other is text, such as the type in ``vector<int>``.
_LAYOUT_TAGS = frozenset(
    "a abbr address article aside b bdi bdo blockquote br center caption cite code col colgroup dd "
    "del details dfn div dl dt em figcaption figure font footer h1 h2 h3 h4 h5 h6 header hr i ins "
    "kbd li main mark nav ol p pre q rp rt ruby s samp section small span strong sub summary sup "
    "table tbody td tfoot th thead time tr tt u ul var wbr".split()
)
_TABLE_TAGS = frozenset("table caption colgroup col thead tbody tfoot tr td th".split())
_VOID_TAGS = frozenset("br hr wbr col".split())
#: In one case throughout: ``<Li>`` is a type.
_BREAKING_TAG = re.compile(
    r"</?(?:br|p|div|li|h[1-6]|caption|summary|BR|P|DIV|LI|H[1-6]|CAPTION|SUMMARY)"
    r"(?=[\s/>])[^<>]*>"
)
_PRE = re.compile(
    r"<pre(?=[\s>])[^<>]*>\n?(?P<pre>.*?)(?:</pre\s*>|\Z)(?P<table>)", re.DOTALL | re.IGNORECASE
)
_PRE_OR_TABLE = re.compile(
    r"<pre(?=[\s>])[^<>]*>(?P<pre>)|<table(?=[\s>])[^<>]*>(?P<table>.*?)</table\s*>",
    re.DOTALL | re.IGNORECASE,
)
_TABLE_END = re.compile(r"</table\s*>", re.IGNORECASE)
_ROW = re.compile(r"<tr(?=[\s>])[^<>]*>(.*?)(?=<tr[\s>]|</tr\s*>|\Z)", re.DOTALL | re.IGNORECASE)
_CELL = re.compile(
    r"<(t[dh])(?=[\s>])([^<>]*)>(.*?)(?=<t[dh][\s>]|</t[dhr]\s*>|</t(?:head|body|foot)\s*>|\Z)",
    re.DOTALL | re.IGNORECASE,
)
_CAPTION_TAG = re.compile(r"<caption[^<>]*>(.{0,5000}?)</caption\s*>", re.DOTALL | re.IGNORECASE)
_BETWEEN_CELLS = re.compile(r"(</t[dh]\s*>)\s+(?=<t[dh][\s>])", re.IGNORECASE)
_TABLE_ALIGN = re.compile(r"(?:align\s*=\s*|text-align:\s*)[\"']?(center|right)", re.IGNORECASE)
#: Pieces of HTML that one table may be spread over.
_PIECES = 1000
#: Word opens no table with more.
_COLUMNS = 63
_DEFINITION = re.compile(r"\[(?!\])((?:[^\[\]\n\\]|\\.)+)\]:[ \t]*(\S*)")
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG_STYLES = {
    "sub": "sub", "sup": "sup", "b": "bold", "strong": "bold", "i": "italic", "em": "italic",
    "u": "underline", "s": "strike", "del": "strike", "code": "code", "kbd": "code",
}  # fmt: skip

_TEXT_WIDTH = Cm(16)
_PICTURE_HEIGHT = Cm(20)
_PICTURE_SIDE = 2000
#: What is unpacked at once; each pixel takes four bytes of the memory this process may use.
_PICTURE_PIXELS = 64_000_000
#: Unpacking WebP, AVIF and other formats takes a second copy too, and both are held at once.
_OTHER_PIXELS, _OTHER_TRANSPARENT_PIXELS = 24_000_000, 20_000_000
_PLAIN_FORMATS = frozenset({"JPEG", "PNG", "TIFF", "GIF", "BMP"})
#: Making a picture smaller takes a second copy of one that can be seen through.
_TRANSPARENT_PIXELS = 48_000_000
_INDENT = 420  # twentieths of a point: two characters of body text
#: Chinese and Latin fonts have lines of different height, and one row would hold text at two
#: heights. A fixed line puts both on the same one; what is higher than a line needs its own.
_CELL_LINE = Pt(17)
_HIGHER_THAN_A_LINE = [
    qn("w:drawing"),
    *(
        f"{_MATH}{name}"
        for name in (
            "f",
            "nary",
            "rad",
            "limLow",
            "limUpp",
            "m",
            "eqArr",
            "acc",
            "bar",
            "groupChr",
            "borderBox",
        )
    ),
]
_LEVELS = 9
#: Past this many steps to the right too little of the line is left.
_INDENTS = 12
_BODY, _HEADING, _MONO = ("Times New Roman", "宋体"), ("Arial", "黑体"), ("Courier New", "宋体")


#: As equations; as equations whose signs all have a font here, for a PDF; or as LaTeX source.
Formulas = Literal["word", "pdf", "source"]


@dataclass(slots=True)
class Style:
    """How a piece of text looks."""

    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    code: bool = False
    sub: bool = False
    sup: bool = False
    link: str = ""


@dataclass(frozen=True, slots=True)
class Place:
    """Where a block stands: its list level, the numbering of its first line, and quotations."""

    level: int = 0
    number: int | None = None
    quotes: int = 0


@dataclass(slots=True)
class Report:
    """What could not be carried over as it was."""

    formulas_as_source: list[str] = field(default_factory=list)
    missing_pictures: list[str] = field(default_factory=list)
    interactive: list[str] = field(default_factory=list)
    diagrams_as_source: int = 0
    tables_as_text: int = 0
    lost_characters: int = 0


class _Mark(Enum):
    """Where a table that is written as text begins a row or a cell."""

    ROW = auto()
    CELL = auto()


class _Definitions(dict[str, Any]):
    """The link definitions of a text, which know whether a link asked for them."""

    def __init__(self) -> None:
        super().__init__()
        self.used: Counter[str] = Counter()

    def get(self, label: str, default: Any = None) -> Any:
        if label in self:
            self.used[label] += 1
        return super().get(label, default)


def _definition(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """A footnote, or an entry of a list of sources, is a paragraph and not the address of a link."""

    def at(line: int) -> re.Match[str] | None:
        return _DEFINITION.match(state.src, state.bMarks[line] + state.tShift[line])

    found = at(start)
    if silent or not found or state.is_code_block(start):
        return False
    if not found[1].startswith("^") and re.search(r"[:/.#]", found[2]):
        return bool(reference(state, start, end, silent))
    whole, state.lineMax = state.lineMax, start + 1
    while state.lineMax < end and not state.isEmpty(state.lineMax) and not at(state.lineMax):
        state.lineMax += 1
    try:
        return bool(paragraph(state, start, state.lineMax, silent))
    finally:
        state.lineMax = whole


def _html_pictures(state: StateCore) -> None:
    """``<img>`` becomes the same token as a Markdown picture."""
    for block in state.tokens:
        for token in block.children or ():
            if token.type == "html_inline" and (tag := _TAG.fullmatch(token.content)):
                if tag[2].lower() == "img" and not tag[1]:
                    attributes = _attributes(tag)
                    token.type, token.tag = "image", "img"
                    token.meta = {"source": token.content}
                    token.content = attributes.get("alt", "")
                    token.attrs = {"src": attributes.get("src", "")}


def _attributes(tag: re.Match[str]) -> dict[str, str]:
    return {
        name.lower(): unescape(double or single or bare)
        for name, double, single, bare in _ATTRIBUTE.findall(tag[3])
    }


def _emphasis(state: StateInline, silent: bool) -> bool:
    """The standard rule, except that a CJK neighbour never prevents emphasis.

    Chinese has no spaces: by the standard rule ``**重点：**后文`` keeps its asterisks.
    """
    marker = state.src[state.pos]
    if silent or marker not in "*_":
        return False
    scanned = state.scanDelims(state.pos, marker == "*")
    can_open, can_close = scanned.can_open, scanned.can_close
    if marker == "*":
        start, end = state.pos, state.pos + scanned.length
        before = state.src[start - 1] if start else " "
        after = state.src[end] if end < state.posMax else " "
        if _CJK.match(before) or _CJK.match(after):
            can_open = can_open or not after.isspace()
            can_close = can_close or not before.isspace()
    from markdown_it.rules_inline.state_inline import Delimiter

    for _ in range(scanned.length):
        token = state.push("text", "", 0)
        token.content = marker
        state.delimiters.append(
            Delimiter(
                marker=ord(marker),
                length=scanned.length,
                token=len(state.tokens) - 1,
                end=-1,
                open=can_open,
                close=can_close,
            )
        )
    state.pos += scanned.length
    return True


def _parser() -> MarkdownIt:
    # The usual limit drops whatever is nested deeper than some ten lists.
    options = {"html": True, "maxNesting": 100, "inline_definitions": True}
    parser = MarkdownIt("commonmark", options).enable(["table", "strikethrough"])
    parser.inline.ruler.at("emphasis", _emphasis)
    parser.block.ruler.at("reference", _definition)
    parser.core.ruler.push("html_pictures", _html_pictures)
    # Whether an address can be used is decided where it is used.
    parser.validateLink = lambda _url: True  # type: ignore[method-assign]
    return parser


def pictures_in(content: str, *, answer: bool = False) -> list[str]:
    """Addresses of the pictures in a text, in order and without repeats."""
    if answer:
        content = answer_markdown(content).markdown
    spans = Spans(content)
    found: dict[str, None] = {}
    tokens = _parser().parse(spans.restore_code(spans.text))
    for token in tokens:
        for child in _words_of_html(token) if token.type == "html_block" else token.children or ():
            if child.type == "image" and (source := _source(child, spans)):
                found[source] = None
    return list(found)


def _source(token: Token, spans: Spans) -> str:
    return unquote(spans.restore(str(token.attrGet("src") or "")))


def _words_of_html(token: Token) -> list[Token]:
    """The words of a piece of HTML as Markdown reads them; its layout has no counterpart here."""
    text = _without_comments(token.content)
    text = _BETWEEN_CELLS.sub(r"\1", text)
    text = _BREAKING_TAG.sub("\n", text)

    def layout(tag: re.Match[str]) -> str:
        return "" if tag[2].lower() in _LAYOUT_TAGS else tag[0]

    # A line of nothing but tags, such as the start of a link, joins the next one.
    lines = [
        line.strip() + ("  \n" if _TAG.sub(layout, line).strip() else "")
        for line in text.splitlines()
    ]
    inline = _parser().parseInline("".join(lines).strip())
    return (inline[0].children or []) if inline else []


def _after(place: Place, written: bool) -> Place:
    """Only the first line of a list item has its mark."""
    return replace(place, number=None) if written else place


def _is_type(tag: re.Match[str], before: str, closed: set[str]) -> bool:
    """``Node<Table>``: a name of a tag that nothing closes, joined to a word or written as a name."""
    name = tag[2]
    if tag[1] or "=" in tag[3] or name in closed or name.lower() in _VOID_TAGS:
        return False
    named = name[0].isupper() and not name.isupper()
    return len(name) == 1 or named or bool(re.search(r"[A-Za-z0-9_]$", before))


def _whole_tables(tokens: list[Token]) -> Iterator[Token]:
    """An empty line ends a piece of HTML; a table in several pieces is put together again."""
    opened = [
        len(re.findall(r"<table[\s>]", token.content, re.IGNORECASE))
        - len(_TABLE_END.findall(token.content))
        if token.type == "html_block"
        else None
        for token in tokens
    ]
    index = 0
    while index < len(tokens):
        token, last, depth = tokens[index], index, opened[index] or 0
        while depth > 0 and last + 1 < min(len(tokens), index + _PIECES):
            more = opened[last + 1]
            if more is None:
                break
            last, depth = last + 1, depth + more
        if last > index and depth == 0:
            pieces = [piece.content for piece in tokens[index : last + 1]]
            token = Token("html_block", "", 0, content="\n".join(pieces))
            index = last
        yield token
        index += 1


def _blocks_of_html(html: str) -> Iterator[re.Match[str]]:
    """The tables and the preformatted parts in order."""
    ends = [end.end() for end in _TABLE_END.finditer(html)]
    at = 0
    while True:
        # A table that never closes is none, and is not looked for again from each of its tags.
        block = _PRE_OR_TABLE.search(html, at, ends[-1]) if ends else None
        if block is None:
            block = _PRE.search(html, at)
        elif block["pre"] is not None:
            block = _PRE.match(html, block.start())
        if block is None:
            return
        yield block
        at = block.end()


def _comments(html: str) -> list[str]:
    return _COMMENT.findall(html, 0, html.rfind("-->") + 3) if "-->" in html else []


def _without_comments(html: str) -> str:
    end = html.rfind("-->") + 3 if "-->" in html else 0
    return _COMMENT.sub("", html[:end]) + html[end:]


def _rows_of_html(html: str) -> list[list[tuple[list[Token], bool, str]]] | None:
    """The cells of a table; None if some span several places or anything stands between them."""
    if re.search(
        r"(?:col|row)span\s*=\s*[\"']?(?![\"']?1\b)|<(?:table|pre)[\s>]", html, re.IGNORECASE
    ):
        return None
    between = _TAG.sub("", _ROW.sub(lambda row: _CELL.sub("", row[1]), html))
    rows = [
        [
            (
                _words_of_html(Token("html_block", "", 0, content=cell[3])),
                cell[1].lower() == "th",
                align[1].lower() if (align := _TABLE_ALIGN.search(cell[2])) else "",
            )
            for cell in _CELL.finditer(row[1])
        ]
        for row in _ROW.finditer(html)
    ]
    rows = [row for row in rows if row]
    if between.strip() or not rows or max(map(len, rows)) > _COLUMNS:
        return None
    return rows


def _characters(text: str) -> Counter[str]:
    """Letters and digits, and the dollar signs that a formula in the wrong place would cost."""
    return Counter(char for char in unescape(text) if char.isalnum() or char == "$")


class _Writer:
    def __init__(
        self,
        spans: Spans,
        pictures: dict[str, bytes],
        definitions: _Definitions,
        *,
        chinese: bool,
        formulas: Formulas,
    ) -> None:
        self.document: Any = Document()
        self.report = Report()
        #: Letters and digits written, or left out for a reason; the rest of the text went missing.
        self.accounted: Counter[str] = Counter()
        self._spans = spans
        self._pictures = pictures
        self._definitions = definitions
        self._chinese = chinese
        self._formulas = formulas
        self._next_picture = 1
        self._set_up_page()
        self._bullets, self._numbers = self._define_lists()
        self._bullet_list = self._new_list(self._bullets)

    # ---- page, fonts and lists -------------------------------------------

    def _set_up_page(self) -> None:
        section = self.document.sections[0]
        section.page_width, section.page_height = Cm(21), Cm(29.7)
        section.left_margin = section.right_margin = Cm(2.5)
        section.top_margin = section.bottom_margin = Cm(2.5)
        styles = self.document.styles
        normal = styles["Normal"]
        normal.font.size = Pt(11)
        normal.paragraph_format.space_after = Pt(6)
        normal.paragraph_format.line_spacing = 1.15
        self._fonts(normal.element.get_or_add_rPr(), _BODY)
        # Without the language, a font for all of East Asia may draw the Japanese shapes.
        language = OxmlElement("w:lang")
        language.set(qn("w:val"), "en-US")
        language.set(qn("w:eastAsia"), "zh-CN")
        normal.element.get_or_add_rPr().append(language)
        for level, size in enumerate((18, 15, 13, 12, 11, 11), start=1):
            heading = styles[f"Heading {level}"]
            heading.font.size, heading.font.bold, heading.font.italic = Pt(size), True, False
            heading.font.color.rgb = RGBColor(0, 0, 0)
            heading.paragraph_format.space_before = Pt(12 if level < 4 else 8)
            heading.paragraph_format.space_after = Pt(6)
            self._fonts(heading.element.get_or_add_rPr(), _HEADING)

    @staticmethod
    def _fonts(properties: Any, fonts: tuple[str, str]) -> None:
        element = properties.find(qn("w:rFonts"))
        if element is None:
            element = OxmlElement("w:rFonts")
            properties.insert(0, element)
        element.attrib.clear()
        latin, east_asian = fonts
        for name in ("ascii", "hAnsi", "cs"):
            element.set(qn(f"w:{name}"), latin)
        element.set(qn("w:eastAsia"), east_asian)

    def _define_lists(self) -> tuple[int, int]:
        """The template's own list styles share one count, so every list would go on from the last."""
        numbering = self.document.part.numbering_part.element
        taken = [
            int(node.get(qn("w:abstractNumId"))) for node in numbering.findall(qn("w:abstractNum"))
        ]
        first = max(taken, default=-1) + 1
        at = next(
            (i for i, node in enumerate(numbering) if node.tag == qn("w:num")), len(numbering)
        )
        for offset, numbered in enumerate((False, True)):
            levels = "".join(self._list_level(level, numbered) for level in range(_LEVELS))
            numbering.insert(
                at + offset,
                parse_xml(
                    f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{first + offset}">'
                    f'<w:multiLevelType w:val="multilevel"/>{levels}</w:abstractNum>'
                ),
            )
        return first, first + 1

    @staticmethod
    def _list_level(level: int, numbered: bool) -> str:
        if numbered:
            style = ("decimal", "lowerLetter", "lowerRoman")[level % 3]
            text, fonts = f"%{level + 1}.", ""
        else:
            style, text = "bullet", "•◦▪"[level % 3]
            fonts = '<w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/></w:rPr>'
        return (
            f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/><w:numFmt w:val="{style}"/>'
            f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/><w:pPr>'
            f'<w:ind w:left="{_INDENT * (level + 1)}" w:hanging="{_INDENT}"/></w:pPr>{fonts}</w:lvl>'
        )

    def _new_list(self, abstract: int, level: int = 0, start: int = 1) -> int:
        numbering = self.document.part.numbering_part.element
        taken = [int(node.get(qn("w:numId"))) for node in numbering.findall(qn("w:num"))]
        number = max(taken, default=0) + 1
        numbering.append(
            parse_xml(
                f'<w:num {nsdecls("w")} w:numId="{number}"><w:abstractNumId w:val="{abstract}"/>'
                f'<w:lvlOverride w:ilvl="{level}"><w:startOverride w:val="{start}"/>'
                "</w:lvlOverride></w:num>"
            )
        )
        return number

    # ---- blocks ----------------------------------------------------------

    def write(self, tokens: list[Token]) -> None:
        """Walk the flat token list; the stack holds the lists that are open."""
        tokens = list(_whole_tables(tokens))
        lists: list[int] = []
        quotes = 0
        numbered_line: int | None = None
        heading = 0
        index = 0
        while index < len(tokens):
            token = tokens[index]
            place = Place(len(lists), numbered_line, quotes)
            match token.type:
                case "heading_open":
                    heading = int(token.tag[1])
                case "heading_close":
                    heading = 0
                case "inline":
                    self._text_block(token, place, heading)
                    numbered_line = None
                case "bullet_list_open":
                    lists.append(self._bullet_list)
                case "ordered_list_open":
                    level = min(len(lists), _LEVELS - 1)
                    start = int(token.attrGet("start") or 1)
                    lists.append(self._new_list(self._numbers, level, start))
                case "bullet_list_close" | "ordered_list_close":
                    lists.pop()
                case "list_item_open":
                    self._account(token.info)
                    numbered_line = lists[-1]
                case "list_item_close":
                    if numbered_line is not None:  # An item without any text still has its mark.
                        self._paragraph(replace(place, number=numbered_line))
                    numbered_line = None
                case "blockquote_open":
                    quotes += 1
                case "blockquote_close":
                    quotes -= 1
                case "fence" | "code_block":
                    self._code_block(token, place)
                    numbered_line = None
                case "hr":
                    self._rule()
                case "html_block":
                    if self._html_block(token, place):
                        numbered_line = None
                case "definition":
                    self._unused_definition(token, place)
                case "table_open":
                    end = next(
                        i for i in range(index, len(tokens)) if tokens[i].type == "table_close"
                    )
                    if numbered_line is not None:
                        self._paragraph(place)
                        numbered_line = None
                    self._table(tokens[index:end], place)
                    index = end
            index += 1

    def _account(self, text: str) -> None:
        self.accounted.update(_characters(self._spans.restore(text)))

    def _account_address(self, address: str) -> None:
        """An address counts both as it was written and as it is read, with or without ``%20``."""
        self._account(address if unquote(address) == address else f"{address} {unquote(address)}")

    def _unused_definition(self, token: Token, place: Place) -> None:
        """A definition no link asks for is a line the student wrote to be read."""
        meta = token.meta
        kept = self._definitions[meta["id"]]
        address = unquote(meta["url"])
        if meta["id"] in self._definitions.used and kept["href"] == meta["url"]:
            uses = 1 + self._definitions.used[meta["id"]]
            self._account(f"{meta['label'] * uses} {meta['title']}")
            self._account_address(meta["url"])
            return
        title = f' "{meta["title"]}"' if meta["title"] else ""
        self._account_address(meta["url"])
        text = self._spans.restore(f"[{meta['label']}]: {address}{title}")
        self._run(self._paragraph(place), text, Style())

    def _paragraph(self, place: Place, style: str | None = None) -> Any:
        paragraph = self.document.add_paragraph(style=style)
        indent = _INDENT * min(min(place.level, _LEVELS) + place.quotes, _INDENTS)
        properties = paragraph._p.get_or_add_pPr()
        if place.number is not None:
            level = min(place.level, _LEVELS) - 1
            properties.append(
                parse_xml(
                    f'<w:numPr {nsdecls("w")}><w:ilvl w:val="{level}"/>'
                    f'<w:numId w:val="{place.number}"/></w:numPr>'
                )
            )
        if place.level:
            paragraph.paragraph_format.space_after = Pt(3)
        if place.quotes:
            # Order matters inside w:pPr, and python-docx places only what it knows.
            border = parse_xml(
                f'<w:pBdr {nsdecls("w")}><w:left w:val="single" w:sz="12" w:space="8" '
                'w:color="A6A6A6"/></w:pBdr>'
            )
            properties.insert_element_before(
                border, "w:shd", "w:tabs", "w:spacing", "w:ind", "w:jc", "w:rPr"
            )
        if indent and (place.number is None or place.quotes):
            hanging = _INDENT if place.number is not None else 0
            properties.get_or_add_ind().set(qn("w:left"), str(indent))
            if hanging:
                properties.get_or_add_ind().set(qn("w:hanging"), str(hanging))
        return paragraph

    def _text_block(self, token: Token, place: Place, heading: int) -> bool:
        """One Markdown paragraph; displayed formulas and pictures break it into several.

        False when there was nothing to write.
        """
        written = False
        paragraph: Any = None
        waiting = ""  # A line break is a space only if text follows it.
        for item, style in self._pieces(token.children or [], Style()):
            if item == " " and not style.code:
                waiting = " "
                continue
            alone = (isinstance(item, Span) and item.display) or (
                isinstance(item, Token) and item.type == "image" and not heading
            )
            if alone and not (isinstance(item, Token) and self._is_inline_picture(token)):
                self._standing_alone(item, place)
                written = True
                place, paragraph, waiting = replace(place, number=None), None, ""
                continue
            if paragraph is None:
                if isinstance(item, str) and not item.strip():
                    continue
                paragraph = self._paragraph(place, f"Heading {heading}" if heading else None)
                written = True
                place = replace(place, number=None)
                if isinstance(item, str):
                    item = item.lstrip()
            elif waiting:
                self._run(paragraph, waiting, style)
            waiting = ""
            self._add(paragraph, item, style)
        return written

    @staticmethod
    def _is_inline_picture(token: Token) -> bool:
        """A picture in the middle of a sentence, such as an icon, stays there."""
        children = token.children or []
        return any(
            child.type == "text" and child.content.strip() for child in children
        ) and not any(child.type in {"softbreak", "hardbreak"} for child in children)

    def _standing_alone(self, item: Span | Token, place: Place) -> None:
        if isinstance(item, Token):
            paragraph = self._paragraph(place)
            if place.number is None and not place.level:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            shown = self._picture(paragraph, item)
            if shown:
                paragraph.paragraph_format.keep_with_next = True
            if shown and _CAPTION.match(item.content):
                caption = self._paragraph(replace(place, number=None))
                caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
                self._add(caption, item.content, Style())
            return
        paragraph = self._paragraph(place)
        body = self._formula(item)
        if body is None:
            self._run(paragraph, item.source, Style(code=True))
            return
        paragraph._p.append(
            parse_xml(
                f"<m:oMathPara {_MATH_NS} {nsdecls('w')}><m:oMath>{body}</m:oMath></m:oMathPara>"
            )
        )

    def _code_block(self, token: Token, place: Place) -> None:
        language = token.info.strip().split(" ")[0].lower() if token.info else ""
        self._account(token.info)
        if language in {"mermaid", "plantuml", "dot", "graphviz"}:
            self.report.diagrams_as_source += 1
        paragraph = self._paragraph(place)
        paragraph.paragraph_format.line_spacing = 1.0
        paragraph._p.get_or_add_pPr().insert_element_before(
            parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="F2F2F2"/>'),
            "w:tabs", "w:spacing", "w:ind", "w:jc", "w:rPr",
        )  # fmt: skip
        self._run(paragraph, self._spans.restore(token.content).rstrip("\n"), Style(code=True))

    def _rule(self) -> None:
        paragraph = self.document.add_paragraph()
        paragraph._p.get_or_add_pPr().insert_element_before(
            parse_xml(
                f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="1" '
                'w:color="A6A6A6"/></w:pBdr>'
            ),
            "w:shd", "w:tabs", "w:spacing", "w:ind", "w:jc", "w:rPr",
        )  # fmt: skip

    def _html_block(self, token: Token, place: Place) -> bool:
        written, at = False, 0
        for comment in _comments(token.content):
            self._account(comment)
        html = _without_comments(token.content)
        for block in _blocks_of_html(html):
            table = block["table"] or ""
            rows = _rows_of_html(_CAPTION_TAG.sub("", table)) if table else None
            if block["pre"] is None and rows is None:
                continue
            written |= self._html_text(html[at : block.start()], _after(place, written))
            at = block.end()
            if rows is None:
                self._preformatted(block, _after(place, written))
            else:
                caption = _CAPTION_TAG.search(table)
                if caption:
                    self._html_text(caption[1], _after(place, written))
                elif place.number is not None and not written:
                    self._paragraph(place)
                for tag in _TAG.finditer(block[0]):
                    if tag[2].lower() in _TABLE_TAGS or _BREAKING_TAG.fullmatch(tag[0]):
                        self._account(tag[0])
                self._cells(rows)
            written = True
        return self._html_text(html[at:], _after(place, written)) or written

    def _html_text(self, html: str, place: Place) -> bool:
        for left_out in _BREAKING_TAG.findall(html):
            self._account(left_out)
        children = _words_of_html(Token("html_block", "", 0, content=html))
        return self._text_block(Token("inline", "", 0, children=children), place, 0)

    def _preformatted(self, block: re.Match[str], place: Place) -> None:
        """Its spaces and lines are the point, as in a program."""

        def without_layout(tag: re.Match[str]) -> str:
            if tag[2].lower() not in _LAYOUT_TAGS or _is_type(tag, "", closed):
                return tag[0]
            self._account(tag[0])
            return ""

        closed = {tag[2] for tag in _TAG.finditer(block["pre"]) if tag[1]}
        text = _TAG.sub(without_layout, block["pre"])
        self._account(block[0][: block.start("pre") - block.start()])
        self._account(block[0][block.end("pre") - block.start() :])
        self._code_block(Token("code_block", "", 0, content=unescape(text)), place)

    # ---- tables ----------------------------------------------------------

    def _table(self, tokens: list[Token], place: Place) -> None:
        rows: list[list[tuple[list[Token], bool, str]]] = []
        header, align = False, ""
        for token in tokens:
            if token.type == "tr_open":
                rows.append([])
            elif token.type in {"th_open", "td_open"}:
                header = token.type == "th_open"
                align = str(token.attrGet("style") or "").removeprefix("text-align:")
            elif token.type == "inline":
                rows[-1].append((token.children or [], header, align))
        self._cells(rows)

    def _cells(self, rows: list[list[tuple[list[Token], bool, str]]]) -> None:
        width = max(len(row) for row in rows)
        table = self.document.add_table(rows=len(rows), cols=width, style="Table Grid")
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for row, cells in zip(table.rows, rows, strict=True):
            if cells and cells[0][1]:
                repeat = OxmlElement("w:tblHeader")
                row._tr.get_or_add_trPr().append(repeat)
            for cell, (children, is_header, side) in zip(row.cells, cells, strict=False):
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                paragraph = cell.paragraphs[0]
                paragraph.paragraph_format.space_after = Pt(2)
                paragraph.paragraph_format.space_before = Pt(2)
                paragraph.alignment = {
                    "center": WD_ALIGN_PARAGRAPH.CENTER,
                    "right": WD_ALIGN_PARAGRAPH.RIGHT,
                }.get(side, WD_ALIGN_PARAGRAPH.LEFT)
                for item, style in self._pieces(children, Style(bold=is_header)):
                    self._add(paragraph, item, style)
                paragraph.paragraph_format.line_spacing = (
                    1.0 if any(paragraph._p.iter(*_HIGHER_THAN_A_LINE)) else _CELL_LINE
                )
        # Two tables without a paragraph between them become one.
        self.document.add_paragraph().paragraph_format.space_after = Pt(0)

    # ---- text ------------------------------------------------------------

    def _pieces(
        self, children: list[Token], style: Style
    ) -> Iterator[tuple[str | Span | Token, Style]]:
        """The text of a block in order, each piece with its looks."""
        between = ""
        in_row = empty_cell = False
        new_line = True
        for item, look in self._marked_pieces(children, style):
            if item is _Mark.ROW:
                between, in_row = "" if new_line else "\n", False
            elif item is _Mark.CELL:
                # A cell that ended with a line break is apart from the next one already.
                if in_row and (empty_cell or not new_line):
                    between += " | "
                in_row = empty_cell = True
            elif item == "\n" and in_row and empty_cell:
                continue  # A paragraph that opens a cell starts on the line of the cell.
            else:
                if between:
                    yield between, style
                    between = ""
                yield item, look
                empty_cell, new_line = False, item == "\n"

    def _marked_pieces(
        self, children: list[Token], style: Style
    ) -> Iterator[tuple[str | Span | Token | _Mark, Style]]:
        address = shown = ""  # Of the link around the current piece, and its words so far.
        tags = [_TAG.fullmatch(t.content) if t.type == "html_inline" else None for t in children]
        closed = {tag[2] for tag in tags if tag and tag[1]}
        for index, token in enumerate(children):
            text: str | None = None
            tag = tags[index]
            name = tag[2].lower() if tag else ""
            attributes = _attributes(tag) if tag else {}
            match token.type:
                case "strong_open" | "strong_close":
                    style = replace(style, bold=token.nesting == 1)
                case "em_open" | "em_close":
                    style = replace(style, italic=token.nesting == 1)
                case "s_open" | "s_close":
                    style = replace(style, strike=token.nesting == 1)
                case "code_inline":
                    text = self._spans.restore(token.content)
                    yield text, replace(style, code=True)
                case "image":
                    yield token, style
                case "hardbreak":
                    yield "\n", style
                case "softbreak":
                    # A line that ends in Chinese goes on without a space.
                    around = (children[index - 1 : index], children[index + 1 : index + 2])
                    before = around[0][0].content[-1:] if around[0] else ""
                    after = around[1][0].content[:1] if around[1] else ""
                    if not (_CJK.match(before) and _CJK.match(after)):
                        yield " ", style
                case "link_open" | "link_close":
                    pass
                case "html_inline":
                    if token.content.startswith("<!--"):
                        self._account(token.content)
                    elif (
                        tag is None
                        or name not in _LAYOUT_TAGS
                        or _is_type(tag, children[index - 1].content if index else "", closed)
                    ):
                        text = self._spans.restore(token.content)
                        yield text, style
                        continue
                    else:
                        self._account(token.content)
                        if name in _TAG_STYLES:
                            style = replace(style, **{_TAG_STYLES[name]: not tag[1]})
                        elif name == "br":
                            yield "\n", style
                        elif name == "table":
                            self.report.tables_as_text += not tag[1]
                            yield _Mark.ROW, style
                        elif name == "tr" and not tag[1]:
                            yield _Mark.ROW, style
                        elif name in {"td", "th"} and not tag[1]:
                            yield _Mark.CELL, style
                case _:
                    text = token.content
                    for part in self._spans.split(token.content):
                        yield part, style
            if text:
                shown += text
            if token.type == "link_open" or (name == "a" and tag and not tag[1]):
                href = str(token.attrGet("href") or attributes.get("href", ""))
                address, shown = self._spans.restore(href), ""
                self._account(str(token.attrGet("title") or ""))
                self._account_address(address)
                if _FOLLOWED.match(address):
                    style = replace(style, link=address)
            elif token.type == "link_close" or (name == "a" and tag):
                style = replace(style, link="")
                plain = unquote(address)
                # An address is written out where nothing leads to it; a place in the text is none.
                if (
                    plain
                    and not _NOT_AN_ADDRESS.match(plain)
                    and plain not in shown
                    and not (_FOLLOWED.match(address) and shown.strip())
                ):
                    yield f"（{plain}）" if self._chinese else f" ({plain})", style
                address = ""

    def _add(self, paragraph: Any, item: str | Span | Token, style: Style) -> None:
        if isinstance(item, Token):
            self._picture(paragraph, item)
        elif isinstance(item, Span):
            body = self._formula(item)
            if body is None:
                self._run(paragraph, item.source, replace(style, code=True))
                return
            paragraph._p.append(parse_xml(f"<m:oMath {_MATH_NS} {nsdecls('w')}>{body}</m:oMath>"))
        else:
            self._run(paragraph, item, style)

    def _run(self, paragraph: Any, text: str, style: Style) -> None:
        self._account(text)
        run = paragraph.add_run(_XML_INVALID.sub("", text))
        font = run.font
        # Unset rather than off: a heading's own weight comes from its style.
        font.bold = style.bold or None
        # Chinese type has no italics; a slanted Song is hard to read, so emphasis is Kai.
        font.italic = (style.italic and not _HAN.search(text)) or None
        font.strike = style.strike or None
        font.underline = style.underline or None
        # One setting under two names: clearing the second would undo the first.
        if style.sub:
            font.subscript = True
        elif style.sup:
            font.superscript = True
        if style.code:
            self._fonts(run._r.get_or_add_rPr(), _MONO)
            font.size = Pt(9.5)
        elif style.italic and _HAN.search(text):
            self._fonts(run._r.get_or_add_rPr(), (_BODY[0], "楷体"))
        if style.link:
            font.color.rgb = RGBColor(0x05, 0x63, 0xC1)
            font.underline = True
            relation = paragraph.part.relate_to(
                style.link, RELATIONSHIP_TYPE.HYPERLINK, is_external=True
            )
            link = OxmlElement("w:hyperlink")
            link.set(qn("r:id"), relation)
            run._r.addprevious(link)
            link.append(run._r)

    def _formula(self, span: Span) -> str | None:
        """A formula as Word's markup; None when its source has to stand in for it."""
        if self._formulas != "source":
            try:
                body = convert(span.math or "", display=span.display)
                if self._formulas == "word" or self._can_be_drawn(body):
                    self._account(span.source.replace("$", "") if span.doubtful else span.source)
                    return body
            except UnsupportedFormula:
                pass
        self.report.formulas_as_source.append(span.source)
        return None

    def _can_be_drawn(self, body: str) -> bool:
        """Whether the fonts here have every sign: a PDF leaves out the ones they lack."""
        signs = {
            char
            for text in re.findall(
                r"<m:t[^>]*>([^<]*)|m:(?:chr|begChr|endChr) m:val=\"([^\"]*)", body
            )
            for char in "".join(text)
            if not char.isascii() and not char.isspace() and not unicodedata.combining(char)
        }
        return all(_has_glyph(char) for char in signs)

    # ---- pictures --------------------------------------------------------

    def _picture(self, paragraph: Any, token: Token) -> bool:
        description = self._spans.restore(token.content).strip()
        source = _source(token, self._spans)
        self._account(f"{description} {token.attrGet('title') or ''}")
        self._account_address(self._spans.restore(str(token.attrGet("src") or "")))
        self._account(token.meta.get("source", ""))
        data = self._pictures.get(source)
        picture = _readable(data) if data else None
        if picture is None:
            embedded = "a picture written into the text" if source.startswith("data:") else ""
            name = description or embedded or source[:80]
            self.report.missing_pictures.append(name)
            words = "图片未能放入" if self._chinese else "Picture not included"
            colon = "：" if self._chinese else ": "
            self._run(paragraph, f"[{words}{colon}{name}]", Style())
            return False
        stream, width, height = picture
        # At 96 dots per inch, unless that is more than the page holds.
        scale = min(1.0, _TEXT_WIDTH / (width * 9525), _PICTURE_HEIGHT / (height * 9525))
        shape = paragraph.add_run().add_picture(stream, width=int(width * 9525 * scale))
        shape._inline.docPr.set("descr", _XML_INVALID.sub("", description))
        paragraph.paragraph_format.line_spacing = 1.0
        return True


@cache
def _has_glyph(char: str) -> bool:
    try:
        found = subprocess.run(  # noqa: S603, S607
            ["fc-list", f":charset={ord(char):x}", "family"],
            capture_output=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(found.stdout.strip())


def _readable(data: bytes) -> tuple[BytesIO, int, int] | None:
    """The picture as PNG or JPEG, which every version of Word opens, with its size in pixels."""
    from PIL import Image, ImageOps

    try:
        with Image.open(BytesIO(data)) as opened:
            photo = opened.format == "JPEG"
            # Photos can be unpacked at a fraction of their size, others only whole.
            opened.draft("RGB", (_PICTURE_SIDE, _PICTURE_SIDE))
            clear = opened.mode in {"RGBA", "LA", "PA"} or "transparency" in opened.info
            if opened.format in _PLAIN_FORMATS:
                limit = _TRANSPARENT_PIXELS if clear else _PICTURE_PIXELS
            else:
                limit = _OTHER_TRANSPARENT_PIXELS if clear else _OTHER_PIXELS
            if opened.width * opened.height > limit:
                return None
            # Smaller first: turning copies the whole picture.
            opened.thumbnail((_PICTURE_SIDE, _PICTURE_SIDE))
            image = ImageOps.exif_transpose(opened).convert("RGB" if photo else "RGBA")
            stream = BytesIO()
            image.save(stream, format="JPEG" if photo else "PNG", quality=90)
            size = image.size
    except Exception:  # noqa: BLE001 - a broken picture must not cost the student the document
        return None
    stream.seek(0)
    return stream, *size


def _plain(markdown_line: str, spans: Spans) -> str:
    """A heading as words for a file name."""
    [inline] = _parser().parseInline(markdown_line)
    text = "".join(
        part if isinstance(part, str) else re.sub(r"[\\{}]", "", part.math or "")
        for part in spans.split(_bare_words(inline))
    )
    return " ".join(text.split())


def _bare_words(inline: Token) -> str:
    return "".join(
        child.content
        if child.type in {"text", "code_inline"}
        else " "
        if child.type in {"softbreak", "hardbreak"}
        else ""
        for child in inline.children or []
    )


def _opening(tokens: list[Token], spans: Spans) -> str:
    """A name from the first words of a text; a formula with commands is no word and ends them."""
    for token in tokens:
        if token.type != "inline":
            continue
        words = ""
        for part in spans.split(_bare_words(token)):
            if isinstance(part, str):
                words += part
            elif "\\" not in (part.math or ""):
                words += re.sub(r"[{}]", "", part.math or "")
            elif says_enough(phrase := opening_phrase(words)):
                return phrase
            else:
                words = ""
        if phrase := opening_phrase(words):
            return phrase
    return ""


def _title(tokens: list[Token], spans: Spans, front_matter: str) -> str:
    if named := re.search(r"^title:[ \t]*(.+)$", front_matter, re.MULTILINE):
        return named[1].strip().strip("\"'")
    headings = [
        (int(token.tag[1]), tokens[index + 1].content)
        for index, token in enumerate(tokens)
        if token.type == "heading_open"
    ]
    if not headings:
        return ""
    top = [text for level, text in headings if level == 1]
    if len(top) == 1:
        return _plain(top[0], spans)
    # Several sections of one rank: only a heading in front of all text names the whole.
    return _plain(headings[0][1], spans) if tokens[0].type == "heading_open" else ""


def build(
    content: str,
    pictures: dict[str, bytes],
    *,
    markdown: bool = True,
    answer: bool = False,
    formulas: Formulas = "word",
    title: str = "",
    name: str = "",
) -> dict[str, Any]:
    """Return the document as bytes, its title, what it holds, and what was not carried over.

    Args:
        content: The text to put in.
        pictures: Bytes of the pictures, by the address the text gives them.
        markdown: False keeps every line as it is written.
        answer: Whether the text is an answer of teaching, with its marks.
        formulas: How formulas are written.
        title: The title to use instead of the one in the text.
        name: The title of a text that has none; without it, the first words of the text.
    """
    content = _XML_INVALID.sub("", content.replace("\r\n", "\n").replace("\r", "\n"))
    original = _characters(content)
    interactive: list[str] = []
    if answer:
        converted = answer_markdown(content)
        content, interactive = converted.markdown, converted.interactive
        # The marks themselves are Latin words; what was written inside them is not lost by that.
        marks = original - _characters(content)
        original -= Counter({char: count for char, count in marks.items() if char.isascii()})
    front_matter = ""
    if markdown and (match := _FRONT_MATTER.match(content)):
        front_matter, content = match[1], content[match.end() :]
    spans = Spans(content if markdown else "")
    definitions = _Definitions()
    writer = _Writer(
        spans, pictures, definitions, chinese=bool(_HAN.search(content)), formulas=formulas
    )
    writer._account(front_matter)
    if markdown:
        environment: MutableMapping[str, Any] = {"references": definitions}
        tokens = _parser().parse(spans.restore_code(spans.text), environment)
        title = title or _title(tokens, spans, front_matter) or name or _opening(tokens, spans)
        writer.write(tokens)
    else:
        for line in content.split("\n"):
            writer._run(writer._paragraph(Place()), line, Style())
        title = title or name or opening_phrase(content)
    writer.report.interactive = interactive
    writer.report.lost_characters = (original - writer.accounted).total()
    writer.document.core_properties.title = title[:200]
    writer.document.core_properties.author = ""
    writer.document.core_properties.comments = ""
    output = BytesIO()
    writer.document.save(output)
    report = writer.report
    body = writer.document.element.body
    fields = re.findall(r"^([A-Za-z][\w-]*):(?=[ \t]*\S|\n[ \t-])", front_matter, re.MULTILINE)
    return {
        "data": output.getvalue(),
        "title": title,
        "tables": sum(1 for _ in body.iter(qn("w:tbl"))),
        "formulas": sum(1 for _ in body.iter(f"{_MATH}oMath")),
        "pictures": sum(1 for _ in body.iter(qn("w:drawing"))),
        "formulas_as_source": report.formulas_as_source,
        "missing_pictures": report.missing_pictures,
        "interactive": report.interactive,
        "diagrams_as_source": report.diagrams_as_source,
        "tables_as_text": report.tables_as_text,
        "header_fields": [name for name in fields if name != "title"],
        "lost_characters": report.lost_characters,
    }


__all__ = ["build", "pictures_in"]
