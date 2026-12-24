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
from .citation_marks import citation_marks
from .math_delimiters import normalize_double_delimiters
from .presentation import directive
from .source_identity import model_label
from .sp_messages import XmlText

#: A caption longer than this is mostly the running text around the figure.
MAX_CAPTION_CHARS = 400

_IMAGE = re.compile(r"(?<!\\)!\[(?P<alt>(?:\\.|[^\[\]\\\n]|\[[^\[\]\n]*\])*+)\]"
                    r"\((?P<target>(?:[^()\n]|\([^()\n]*\))*+)\)")
#: The same with a figure as its target, whose caption may hold a lone bracket ("[0,1)").
_FIGURE = re.compile(r"(?<!\\)!\[(?P<alt>(?:(?!!\[)[^\n])*?)\]\((?P<target>fig-\d+)\)")
_LONE, _BACK = str.maketrans("[]", "\x04\x05"), str.maketrans("\x04\x05", "[]")
_LINK = re.compile(r"(?<![!\\])\[([^\[\]\n]*)\]\((fig-\d+)\)")
#: Code, which starts at any depth of a list, and formulas: their brackets are not Markdown. What
#: stands between two amounts in dollars may look like one, but a formula holds no id.
_OPAQUE = re.compile(
    r"(?m)(?P<lead>^[ \t>]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*)(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})[^\n]*"
    r"(?:\n(?![ \t>]*(?P=fence)[`~]*[ \t]*$)[^\n]*)*+(?:\n[^\n]*)?"
    r"|(?<![`\\])(?P<ticks>`+)(?!`)[^\n]*?(?<!`)(?P=ticks)(?!`)"
    r"|(?<!\\)\$\$(?:[^$\\]|\\.)*+\$\$|(?<![\\$])\$(?:(?!fig-\d)[^$\\\n]|\\.)++\$|\\\([^\n]*?\\\)")
_HIDDEN = re.compile(r"\x02M(\d+)\x03")
_SLOT = re.compile(r"\x02F(fig-\d+)\x03")
_NAME = re.compile(r"(?:(?<=[\u3400-\u9fff]) )?\x02N(fig-\d+)\x03")
#: The writer cannot know what belongs into the directive, so one of its own shows nothing.
_OWN_DIRECTIVE = re.compile(r"[ \t]*:{2,}figure\[")
#: ``[fig-1]`` in a sentence, with the word for it; without brackets only an id the writer was given counts.
_MENTION = re.compile(r"(?:(?:图|圖|\b[Ff]ig(?:ure|\.)?)[ \t]*)?"
                      r"(?:[\[【](?P<id>fig-\d+)[\]】]|(?<![A-Za-z0-9_\\{/.-])(?P<bare>fig-\d+)(?![A-Za-z0-9_}/-]|\.\w))")
_ITEM = re.compile(r"[ \t>]*(?:[-*+]|\d{1,9}[.)])(?:[ \t]+|$)")

#: The printed number a caption or a label starts with ("图 3-2", "Fig. 11.4a"), unless it is the
#: subject of the caption ("图 2 与图 3 的区别").
_PRINTED = re.compile(
    r"\s*(?P<label>(?>(?:附图|示意图|图|圖|表|Fig(?:ure)?s?\.?|Table|Plate)\s*[(（\[]?\s*"
    r"\d+(?:[A-Za-z](?![A-Za-z]))?(?:\s*[.\-–—_]\d+(?:[A-Za-z](?![A-Za-z]))?)*(?:\s*[)）\]])?))"
    r"(?!\s*(?:[与與和及跟到至的是/~～]|[中里]的|[、,，]\s*(?:图|圖|表|\d|Fig)|(?:and|or|to|vs|with|is|shows?)\b))"
    r"\s*[:：.、]?\s*", re.I)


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


def figure_ids(notes: str) -> tuple[str, ...]:
    """The figures that the notes of a plan name, first use first.

    With or without brackets: planners write "show fig-1 here" as often as ``[fig-1]``. An id that is
    part of a label, a path or a file name belongs to the student's own text.
    """
    return tuple(dict.fromkeys(re.findall(r"(?<![\w{/\\.-])fig-\d+(?![\w}/-]|\.\w)", notes or "", re.ASCII)))


@dataclass(frozen=True)
class PlacedFigures:
    """A reply whose figures and their numbers are marks until the citations have their numbers.

    Attributes:
        text: the reply; without any picture it is the text that was given.
        captions: the writer's caption by figure id, in the order of the reply.
        removed: why each picture or mention was taken out; holds no text of the reply.
    """

    text: str
    captions: Mapping[str, str] = field(default_factory=dict)
    removed: tuple[str, ...] = ()


def place_figures(reply: str, figures: Mapping[str, BridgeFigure], *,
                  named: Collection[str] = ()) -> PlacedFigures:
    """Find the pictures of a reply and take out those that cannot be shown.

    A figure on a line of its own stays there. One in a sentence, a list, a table or a quote
    follows the block it is in, and so does one that is mentioned but not placed; a list or a
    table gets its number in its place.

    Args:
        reply: the writer's text.
        figures: what the writer was given to place, by id.
        named: every id the plan names. Without one the writer knows no ids, and ``[fig-1]`` in
            its text is content.
    """
    ids = {*figures, *named}
    hidden: list[str] = []
    removed: list[str] = []
    captions: dict[str, str] = {}
    out: list[str] = []
    waiting: list[str] = []

    def hide(match: re.Match) -> str:
        lead = match["lead"] or ""
        body = match[0].strip("`~ \n")
        if (match["fence"] or match["ticks"]) and only_figure(body):
            return lead + body  # a placement the writer took for code
        hidden.append(match[0][len(lead):])
        return f"{lead}\x02M{len(hidden) - 1}\x03"

    def restore(text: str) -> str:
        return _HIDDEN.sub(lambda match: hidden[int(match[1])], text)

    def only_figure(text: str) -> bool:
        image, mention = _IMAGE.fullmatch(text), _MENTION.fullmatch(text)
        return bool(image and target(image) in ids or mention and mention["id"] in ids)

    def target(image: re.Match) -> str:
        return (image["target"].split() or [""])[0].strip("<>")

    def take(fid: str, caption: str) -> bool:
        if fid in figures and fid not in captions:
            captions[fid] = caption
            waiting.append(fid)
            return True
        if fid in captions:
            captions[fid] = captions[fid] or caption
        removed.append("repeated" if fid in captions else "unknown_id" if fid.startswith("fig-") else "address")
        return False

    def mark(match: re.Match) -> str:
        fid = match["id"] or match["bare"]
        return f"\x02N{fid}\x03" if ids and (match["id"] or fid in figures) else match[0]

    def flush() -> None:
        for fid in waiting:
            out.extend(["", f"\x02F{fid}\x03", ""])
        waiting.clear()

    text = _OPAQUE.sub(hide, reply)
    if ids:
        text = _FIGURE.sub(lambda m: f"![{m['alt'].translate(_LONE)}]({m['target']})", text)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        alone = _MENTION.fullmatch(line.strip(" \t>*_:：。."))
        if alone and alone["id"] in ids:
            lines[i] = line[:len(line) - len(line.lstrip(" \t>"))] + f"![]({alone['id']})"
    placed = {target(image) for line in lines for image in _IMAGE.finditer(line)}

    in_list = False
    for i, line in enumerate(lines):
        if _OWN_DIRECTIVE.match(line):
            removed.append("written_directive")
            continue
        after_gap = not out or not out[-1].strip()
        item, indented = _ITEM.match(line), line[:1] in (" ", "\t")
        images = list(_IMAGE.finditer(line))
        rest = _IMAGE.sub("", line).rstrip() if images else line
        own_line = bool(images) and not rest.strip(" \t>*_")
        if line.strip() and after_gap and not (in_list and (item or indented)):
            flush()
            in_list = own_line and in_list
        in_list = in_list or bool(item)

        shown = [target(image) for image in images
                 if take(target(image), _MENTION.sub(mark, image["alt"].translate(_BACK)))]
        if own_line:
            above = out[-1] if out else ""
            below = next((other for other in lines[i + 1:] if other.strip()), "")
            if (shown and line[0] == "!" and not (in_list and (not after_gap or below[:1] in (" ", "\t")))
                    and (after_gap or "|" not in above and above[0] != ">")):
                flush()
                in_list = False
                continue
            # The number continues the item, so it stands as deep as what follows it.
            line = below[:len(below) - len(below.lstrip())] * (line[0] == "!" and after_gap) + line
        if shown and (in_list or "|" in rest):
            rest = _IMAGE.sub(lambda image: f"[{target(image)}]" * (target(image) in shown), line).rstrip()
        elif own_line or images and item and not rest[item.end():].strip():
            continue
        if ids:
            rest = _LINK.sub(lambda m: m[0] if m[2] not in ids else f"{m[1]} ([{m[2]}])" if m[1].isascii()
                             else f"{m[1]}（[{m[2]}]）", rest)
        for match in _MENTION.finditer(rest) if ids else ():
            fid = match["id"] or match["bare"]
            if fid in figures and fid not in placed and fid not in captions:
                take(fid, "")
            elif match["id"] and fid not in figures:
                removed.append("unknown_mention")
        out.append(_MENTION.sub(mark, rest))
    flush()

    text = "\n".join(out)
    if captions or removed:
        text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
    return PlacedFigures(restore(text), {fid: restore(caption) for fid, caption in captions.items()},
                         tuple(removed))


def cite_figures(text: str, sources: Mapping[str, int]) -> str:
    """The figures of ``text`` with their source as a ``[c:N]`` mark, for ``render_citations`` to number."""
    return _SLOT.sub(lambda m: f"::figure[{m[1]}][c:{sources[m[1]]}]", text)


def figure_source(figure: BridgeFigure) -> dict[str, object]:
    """The figure as a row of the turn's numbered sources, so that its book joins the reference list."""
    return {"src": _book(figure) or "原书", "title": _book(figure), "book_title": figure.book_title,
            "bib": figure.bib, "document_key": figure.document_key, "library_ref": figure.library_ref,
            "page": figure.page, "source_identity": figure.source_identity}


def render_figures(text: str, placed: PlacedFigures, figures: Mapping[str, BridgeFigure], *,
                   english: bool, given: Collection[int] = ()) -> str:
    """Write the numbers and directives, once ``render_citations`` has numbered the marks of :func:`cite_figures`.

    ``given`` are the sources the writer saw, which its captions may cite. The note is in Chinese;
    ``presentation.localize_notes`` puts it into the language of the reply.
    """
    names = {fid: f"Figure {number}" if english else f"图 {number}"
             for number, fid in enumerate(placed.captions, 1)}

    def named(text: str, unknown: str) -> str:
        def name(match: re.Match) -> str:
            words = names.get(match[1], unknown)
            before, after = match.string[:match.start()], match.string[match.end():]
            apart = before[-1:].isalnum() if english else re.search(r"图[\u3400-\u9fff]$", before)  # "图像 图 1"
            return ((" " if apart else "") + words
                    + (" " if words and after[:1].isalnum() else ""))
        return _NAME.sub(name, text)

    def caption(text: str) -> str:
        """Without the number and the citation marks, which the directive carries."""
        for one in reversed(citation_marks(text, given)):
            if text[:one.start][-1:] != ")":  # f(x)[2] is a value
                text = text[:one.start] + text[one.end:]
        text, _ = normalize_double_delimiters(" ".join(named(text, "").split()), dollars=True)
        for _ in range(2):  # recognized captions can hold the number twice
            text = _PRINTED.sub("", text, count=1) if _PRINTED.match(text) else text
        return text.strip(" ：:，,、；;")

    def write(match: re.Match) -> str:
        fid, reference = match[1], match[2]
        figure = figures[fid]
        printed = _PRINTED.match(figure.label)
        label = printed["label"].strip() if printed else ""
        page = _page(figure)
        note = "，".join(part for part in (f"资料来源：文献[{reference}]", label, page and f"第 {page} 页") if part)
        return directive(
            "figure",
            caption(placed.captions[fid]) or caption(figure.caption) or label or (
                "Figure from the book" if english else "原书插图"),
            level=2, n=names[fid].split()[-1], label=names[fid],
            src=(f"/api/knowledge-bases/{quote(figure.library_ref, safe='')}"
                 f"/visual-assets/{quote(figure.asset_id, safe='')}"),
            source=reference, note=f"（{note}）")

    text = named(text, "the figure in the book" if english else "原书的图")
    return re.sub(r"(?m)^::figure\[(fig-\d+)\]:cite\[(\d+)\]$", write, text)


def _book(figure: BridgeFigure) -> str:
    return (figure.book_title or str((figure.bib or {}).get("title") or "")
            or book_display_name(figure.document_key or ""))


def _page(figure: BridgeFigure) -> int | None:
    page = _int_page(figure.page)
    return page if page is not None and page > 0 else None


_STORED = re.compile(r'(?m)^::figure\[(?P<caption>.*)\]\{(?P<attributes>[^\n]*)\}[ \t]*$')


def figures_as_words(text: str) -> str:
    """A stored reply with one sentence in the place of each figure, for the models to read."""
    def words(match: re.Match) -> str:
        label = re.search(r'\blabel="([^"]*)"', match["attributes"])
        name = label[1] if label else "图"
        caption = re.sub(r"\\([\\`*_\[\]<>:])", r"\1", match["caption"])
        if name.startswith("Fig"):
            return f"({name} was shown here: {caption})"
        return f"（这里放了{name}：{caption}）"

    return _STORED.sub(words, text)


__all__ = ["PlacedFigures", "cite_figures", "figure_ids", "figure_source", "figures_as_words", "figures_block",
           "place_figures", "render_figures"]
