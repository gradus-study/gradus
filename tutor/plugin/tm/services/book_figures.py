"""Figures of books in a reply: what the models read of them, and what the student sees.

The models know a figure as ``fig-N`` and never see its address. The writer places one with
``![caption](fig-N)``; the address, the number and the source note are written here. Every other
picture in a reply would show nothing, so it is taken out.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from urllib.parse import quote

from .bridge import BridgeFigure
from .citation_format import _int_page, book_display_name
from .presentation import directive
from .source_identity import model_label
from .sp_messages import XmlText

#: A caption longer than this is mostly the running text around the figure.
MAX_CAPTION_CHARS = 400

_ID = re.compile(r"fig-\d+")
_IMAGE = re.compile(r"(?<!\\)!\[(?P<alt>[^\n]*?)\]\((?P<target>(?:[^()\n]|\([^()\n]*\))*)\)")
_CODE = re.compile(r"(?m)^ {0,3}(?P<fence>`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}(?P=fence)[`~]*[ \t]*$|\Z)"
                   r"|(?<!`)(?P<ticks>`+)(?!`)[^\n]*?(?<!`)(?P=ticks)(?!`)", re.S)
_MASKED = re.compile(r"\x02C(\d+)\x03")
_SLOT = re.compile(r"\x02F(fig-\d+)\x03")
#: The writer cannot know what belongs into the directive, so one of its own shows nothing.
_OWN_DIRECTIVE = re.compile(r"(?m)^[ \t]*:{2,}figure\[[^\n]*\n?")

_REFERENCE = r"(?:(?:图|圖|\b[Ff]ig(?:ure|\.)?)[ \t]*)?[\[【]?(?<![\w-])(?P<id>fig-\d+)(?![\w-])[\]】]?"
_MENTION = re.compile(r"(?:(?<=[\u3400-\u9fff]) )?" + _REFERENCE + r"(?: (?=[\u3400-\u9fff]))?")
_ALONE = re.compile(r"[\s>*_\-+•]*" + _REFERENCE + r"[\s*_:：。.]*")
#: A parenthesis or clause that only points at the figure: nothing is lost with it.
_POINTS = re.compile(
    r"[ \t]*[（(][ \t]*(?:如|见|參見|参见|[Ss]ee[ \t])?[ \t]*" + _REFERENCE + r"[ \t]*(?:所示)?[ \t]*[)）]"
    r"|(?:如|见|参见)[ \t]*" + _REFERENCE.replace("P<id>", ":") + r"[ \t]*(?:所示)?[ \t]*[，,]")

_BOOK = r"(?:教材|课本|原书|书)(?:里|中|上)?(?:的)?"
_PICTURE = r"(?:原图|插图|示意图|配图|图)"
#: Words that say nothing but "the picture follows".
_LEAD_IN = re.compile(
    rf"(?:(?:如|见|看|请看|参见|可以看)下(?:面(?:的|这张|这幅)?)?图(?:所示)?"
    rf"|(?:这是|下面(?:这张图)?是|下图是)?(?:{_BOOK})?{_PICTURE}(?:如下|见下)?(?:所示)?"
    r"|(?:as shown|see) below"
    r"|(?:here is |here's |this is |below is |see |as shown in )?(?:the |a )?(?:original )?"
    r"(?:figure|diagram|picture|illustration)(?: (?:from|in) (?:the|your) (?:text)?book)?"
    r"(?:(?: is)?(?: shown)? below)?)[ \t]*[:：。.]?", re.I)
_CLAUSE_END = re.compile(r"[。！？!?；;，,]|\.\s")
#: Words that may point at a picture, looked for only to log that some were left without one.
_MAY_POINT = re.compile(r"[下上]图|如图|图中|\b(?:figure|diagram|picture) (?:above|below)\b", re.I)

#: The printed number a caption or a label starts with ("图 3-2", "Fig. 11.4a").
_PRINTED = re.compile(
    r"\s*(?P<label>(?:附图|示意图|图|圖|表|Fig(?:ure)?s?\.?|Table|Plate)\s*[(（\[]?\s*"
    r"\d+(?:[A-Za-z](?![A-Za-z]))?(?:\s*[.\-–—_]\d+(?:[A-Za-z](?![A-Za-z]))?)*\s*[)）\]]?)\s*[:：.、]?\s*", re.I)


def figures_block(figures: Mapping[str, BridgeFigure]) -> str:
    """``<figures>`` for a model: id, printed label, book, page and caption, never an address."""
    rows = []
    for fid, figure in figures.items():
        caption = " ".join(figure.caption.split())
        if len(caption) > MAX_CAPTION_CHARS:
            caption = caption[:MAX_CAPTION_CHARS] + "…"
        rows.append("  " + XmlText.element("figure", caption, (
            ("id", fid), ("label", figure.label or None), ("book", _book(figure) or None),
            ("page", _page(figure)), ("from", model_label(figure.source_identity, None) or None))))
    return "<figures>\n" + "\n".join(rows) + "\n</figures>" if rows else ""


def figure_ids(text: str) -> tuple[str, ...]:
    """The figure ids a plan names, first use first."""
    return tuple(dict.fromkeys(_ID.findall(text or "")))


@dataclass(frozen=True)
class PlacedFigures:
    """A reply whose figures are slots, one a line, until the citations have their numbers.

    Attributes:
        text: the reply; without any picture it is the text that was given.
        captions: the writer's caption by figure id, in the order of the reply.
        removed: why each picture or mention was taken out; holds no text of the reply.
    """

    text: str
    captions: Mapping[str, str] = field(default_factory=dict)
    removed: tuple[str, ...] = ()


def cite_figures(text: str, sources: Mapping[str, int]) -> str:
    """The slots of ``text`` with their source as a ``[c:N]`` mark, for ``render_citations`` to number."""
    return _SLOT.sub(lambda m: f"::figure[{m[1]}][c:{sources[m[1]]}]", text)


def place_figures(reply: str, figures: Mapping[str, BridgeFigure], *, english: bool,
                  named: Collection[str] = ()) -> PlacedFigures:
    """Find the pictures of a reply and take out those that cannot be shown.

    Args:
        reply: the writer's text.
        figures: what the writer was given to place, by id.
        english: the language of the numbers in the text.
        named: every id the plan names. Without one the writer knows no ids, and ``fig-1`` in its
            text is content.
    """
    ids = {*figures, *named}
    removed: list[str] = []
    captions: dict[str, str] = {}
    code: list[str] = []

    def mask(match: re.Match) -> str:
        body = match[0].strip("`~ \n")
        if ids and (_ALONE.fullmatch(body) or (image := _IMAGE.fullmatch(body)) and image["target"] in ids):
            return body  # a placement the writer took for code
        code.append(match[0])
        return f"\x02C{len(code) - 1}\x03"

    text = _CODE.sub(mask, reply)
    text, own = _OWN_DIRECTIVE.subn("", text)
    removed += ["written_directive"] * own

    out: list[str] = []
    waiting: list[str] = []  # slots that would split the table they were found in

    def flush() -> None:
        for fid in waiting:
            out.extend(["", f"\x02F{fid}\x03", ""])
        waiting.clear()

    def take(fid: str, caption: str) -> bool:
        if fid not in figures or fid in captions:
            removed.append("repeated" if fid in captions else "unknown_id" if _ID.fullmatch(fid) else "address")
            return False
        captions[fid] = caption
        waiting.append(fid)
        return True

    for line in text.split("\n"):
        if waiting and not line.lstrip().startswith("|"):
            flush()
        found = [(m["target"].strip().strip("<>"), m["alt"]) for m in _IMAGE.finditer(line)]
        rest = _IMAGE.sub("", line)
        if not found and ids and (alone := _ALONE.fullmatch(line)):
            found, rest = [(alone["id"], "")], ""
        if not found:
            out.append(line)
            continue
        shown = [take(fid, caption) for fid, caption in found]
        if rest.strip(" \t>*_-+•"):
            out.append(rest.rstrip())
        elif not any(shown):
            _drop_lead_in(out)
    flush()
    if not captions and not removed and not ids:
        return PlacedFigures(reply)

    # A figure the writer speaks of but did not place goes behind the paragraph that needs it.
    lines, out = out, []
    for line in lines:
        if waiting and not line.lstrip().startswith("|"):
            flush()
        out.append(line)
        if ids and not _SLOT.fullmatch(line):
            for match in _MENTION.finditer(line):
                if match["id"] in figures and match["id"] not in captions:
                    take(match["id"], "")
    flush()

    order = [match[1] for line in out if (match := _SLOT.fullmatch(line))]
    numbers = {fid: _label(number, english) for number, fid in enumerate(order, 1)}

    def name(match: re.Match) -> str:
        if match["id"] in numbers:
            before, after = match.string[:match.start()], match.string[match.end():]
            space = " " if english and before[-1:].isalnum() else ""
            return space + numbers[match["id"]] + (" " if english and after[:1].isalnum() else "")
        removed.append("unknown_mention")
        return "the figure in the book" if english else "原书的图"

    def unpoint(match: re.Match) -> str:
        if figure_ids(match[0])[0] in numbers:
            return match[0]
        removed.append("unknown_mention")
        return ""

    if ids:
        out = [line if _SLOT.fullmatch(line) else _MENTION.sub(name, _POINTS.sub(unpoint, line)) for line in out]
    if removed and not captions and _MAY_POINT.search("\n".join(out)):
        removed.append("pointer_left")
    text = "\n".join(out)
    if removed or captions:
        text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
    text = _MASKED.sub(lambda m: code[int(m[1])], text)
    return PlacedFigures(text, {fid: _MASKED.sub(lambda m: code[int(m[1])], captions[fid]) for fid in order},
                         tuple(removed))


def _drop_lead_in(lines: list[str]) -> None:
    """Take the words that only announce a picture off the end of ``lines``."""
    last = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), None)
    if last is None:
        return
    line = lines[last].rstrip()
    ends = [m.end() for m in _CLAUSE_END.finditer(line) if m.end() < len(line)]
    start = ends[-1] if ends else 0
    if not _LEAD_IN.fullmatch(line[start:].strip()):
        return
    head = line[:start].rstrip()
    if head.endswith(("，", ",")):
        head = head[:-1] + ("。" if head[-1] == "，" else ".")
    if head:
        lines[last] = head
    else:
        del lines[last:]


def figure_source(figure: BridgeFigure) -> dict[str, object]:
    """The figure as a row of the turn's numbered sources, so that its book joins the reference list."""
    return {"src": _book(figure) or "原书", "title": _book(figure), "book_title": figure.book_title,
            "bib": figure.bib, "document_key": figure.document_key, "library_ref": figure.library_ref,
            "page": figure.page, "source_identity": figure.source_identity}


def render_figures(text: str, placed: PlacedFigures, figures: Mapping[str, BridgeFigure], *,
                   english: bool) -> str:
    """Write the directives, once ``render_citations`` has numbered the marks of :func:`cite_figures`.

    The note is in Chinese; ``presentation.localize_notes`` puts it into the language of the reply.
    """
    numbers = {fid: number for number, fid in enumerate(placed.captions, 1)}

    def write(match: re.Match) -> str:
        fid, reference = match[1], match[2]
        figure = figures[fid]
        printed = _PRINTED.match(figure.label)
        label = printed["label"].strip() if printed else ""
        page = _page(figure)
        note = "，".join(part for part in (f"资料来源：文献[{reference}]", label, page and f"第 {page} 页") if part)
        return directive(
            "figure",
            _caption(placed.captions[fid]) or _caption(figure.caption) or label or (
                "Figure from the book" if english else "原书插图"),
            level=2, n=numbers[fid], label=_label(numbers[fid], english),
            src=(f"/api/knowledge-bases/{quote(figure.library_ref, safe='')}"
                 f"/visual-assets/{quote(figure.asset_id, safe='')}"),
            source=reference, note=f"（{note}）")

    return re.sub(r"(?m)^::figure\[(fig-\d+)\]:cite\[(\d+)\]$", write, text)


def _book(figure: BridgeFigure) -> str:
    return (figure.book_title or str((figure.bib or {}).get("title") or "")
            or book_display_name(figure.document_key or ""))


def _label(number: int, english: bool) -> str:
    return f"Figure {number}" if english else f"图 {number}"


def _page(figure: BridgeFigure) -> int | None:
    page = _int_page(figure.page)
    return page if page is not None and page > 0 else None


def _caption(text: str) -> str:
    """A caption without its number and its citation marks, which the directive carries."""
    text = re.sub(r"\[\d+(?:\s*[,，]\s*\d+)*\]", "", " ".join(text.split()))
    # Recognized captions can hold the number twice.
    for _ in range(2):
        text = _PRINTED.sub("", text, count=1) if _PRINTED.match(text) else text
    return text.strip(" ：:，,、；;")


_STORED = re.compile(r'(?m)^::figure\[(?P<caption>.*)\]\{(?P<attributes>[^\n]*)\}[ \t]*$')


def figures_as_words(text: str) -> str:
    """A stored reply with one sentence in the place of each figure, for the models to read."""
    def words(match: re.Match) -> str:
        label = re.search(r'\blabel="([^"]*)"', match["attributes"])
        name = label[1] if label else "图"
        caption = re.sub(r"\\([\\`*_\[\]<>])", r"\1", match["caption"])
        if name.startswith("Fig"):
            return f"({name} was shown here: {caption})"
        return f"（这里放了{name}：{caption}）"

    return _STORED.sub(words, text)


__all__ = ["PlacedFigures", "cite_figures", "figure_ids", "figure_source", "figures_as_words", "figures_block",
           "place_figures", "render_figures"]
