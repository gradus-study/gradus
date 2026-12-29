# MIT-licensed project file (not derived from DeepTutor sources).
"""Read and render one reflowed source page without materialising a book index."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable, Sequence
from html import escape
from html.parser import HTMLParser
from itertools import groupby
import math
from pathlib import Path
import re
import threading
from typing import Any
import unicodedata
from urllib.parse import quote, urlencode

from deeptutor.services.rag.reflow_figures import (
    Box,
    FigureBox,
    FigureGroup,
    group_figures,
    text_column_width,
)
from deeptutor.services.rag.tm_blocks.models import TmBlock, TmPage
from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry
from deeptutor.services.rag.tm_blocks.page_offsets import TmBlocksPageFile

# Numeric confidence values below this point are unreliable enough that the
# page image is easier to read.  The OCR schema also has an explicit ``low``
# value; that value always takes precedence over a numeric score.
MIN_REFLOW_CONFIDENCE = 0.75
PAGE_CACHE_SIZE = 128
# Ordinary pages render to a few tens of kilobytes. Larger ones are served but
# not kept, so the page cache stays within about 32 MB of text.
MAX_CACHED_PAGE_CHARS = 256 * 1024
# Avoid treating occasional specialist glyphs as corruption; a page dominated
# by private-use or unassigned glyphs has lost its readable character mapping.
MAX_UNKNOWN_GLYPH_RATIO = 0.4

# The reader renders formulas only inside these elements, so a literal dollar
# sign in prose stays text. Source markup can never carry the classes: text is
# escaped and the table sanitizer drops every class attribute.
MATH_CLASS = "tm-reader-math"
MATH_DISPLAY_CLASS = "tm-reader-math-display"
# Tables and captions carry no spans; only here does the reader still look for
# ``$`` delimiters itself.
DOLLAR_MATH_CLASS = "tm-reader-dollar-math"
# The reader sizes these from the custom properties set inline: the share of the
# text column a picture fills in the book, and its printed width.
FIGURE_SIZE_CLASS = "tm-reader-figure-size"
FIGURE_GRID_CLASS = "tm-reader-figure-grid"
CSS_PIXELS_PER_POINT = 96 / 72

_FURNITURE_KINDS = frozenset({"furniture"})
_PICTURE_KINDS = frozenset({"image", "chart"})
_TABLE_TAGS = frozenset(
    {"table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption", "colgroup"}
)
# Dropping these would change what a cell says: 10<sup>8</sup> is not 108.
_CELL_TAGS = frozenset({"sup", "sub", "strong", "b", "i", "em", "ul", "ol", "li"})
_VOID_TAGS = frozenset({"br", "col"})
# Not allowed through, but their edges separate lines of a cell.
_LINE_TAGS = frozenset({"p", "div"})
_TABLE_ATTRS = frozenset({"colspan", "rowspan", "scope"})
_SAFE_SCOPE = frozenset({"row", "col", "rowgroup", "colgroup"})
_DANGEROUS_TAGS = frozenset({"script", "style", "iframe", "object", "embed", "template"})
_IMAGE_TAG_RE = re.compile(r"<img\b", re.IGNORECASE)
_DISPLAY_MATH_RE = re.compile(r"(?<!\\)\$\$([^$]+)\$\$")
# The pairing of ``InlineSpanSplitter``: ``\$`` and ``$$`` never open a formula.
_INLINE_MATH_RE = re.compile(r"\\\$|\$\$|\$(?P<latex>(?:[^$\\]|\\\$|\\(?!\$))*)\$")
# Commands and scripts come first, so their letters are not taken for words.
_LATEX_TOKEN_RE = re.compile(
    r"\\(?:[A-Za-z]+|.)|[_^]\s*[A-Za-z0-9]+|[{}]|[A-Za-z0-9]+|[\u3400-\u9fff]", re.DOTALL
)
# Mixed-case units such as kHz do not match, nor do products such as 2abc.
_WORD_RE = re.compile(r"[A-Za-z][a-z]{2,}|an|as|at|by|in|is|of|on|or|to|up|[\u3400-\u9fff]")
# Function names and units that OCR also writes without a LaTeX command.
_FORMULA_WORDS = frozenset(
    "sin cos tan cot sec csc log exp lim min max sup inf mod gcd det mol rad deg".split()
)
# An unclosed fence runs to the end of the block, as in CommonMark.
_FENCE_RE = re.compile(
    r"^[ \t]*(`{3,})[^\n`]*\n(.*?)(?:^[ \t]*\1`*[ \t]*$|\Z)", re.MULTILINE | re.DOTALL
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ReflowPageError(ValueError):
    """A reflow page cannot be read or rendered safely."""


class _SafeTableParser(HTMLParser):
    """Keep table structure while dropping every unapproved tag and attribute."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._stack: list[str] = []
        self._skip_depth = 0
        self._line_open = False
        self._line_break_due = False

    def _emit_content(self, value: str) -> None:
        if self._line_break_due:
            self.parts.append("<br>")
            self._line_break_due = False
        self.parts.append(value)

    def _end_line(self) -> None:
        self._line_break_due = self._line_break_due or self._line_open
        self._line_open = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        if tag in _DANGEROUS_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in _LINE_TAGS:
            self._end_line()
            return
        if tag == "br":
            self._emit_content("<br>")
            self._line_open = False
            return
        if tag in _CELL_TAGS:
            self._emit_content(f"<{tag}>")
            self._stack.append(tag)
            return
        if tag not in _TABLE_TAGS and tag not in _VOID_TAGS:
            return
        # A new cell or row starts its own first line.
        self._line_open = self._line_break_due = False
        clean_attrs: list[str] = []
        for name, value in attrs:
            name = name.casefold()
            if name not in _TABLE_ATTRS or value is None:
                continue
            if name in {"colspan", "rowspan"}:
                if not value.isdecimal():
                    continue
                number = max(1, min(100, int(value)))
                clean_attrs.append(f'{name}="{number}"')
            elif name == "scope" and value.casefold() in _SAFE_SCOPE:
                clean_attrs.append(f'scope="{value.casefold()}"')
        suffix = f" {' '.join(clean_attrs)}" if clean_attrs else ""
        self.parts.append(f"<{tag}{suffix}>")
        if tag not in _VOID_TAGS:
            self._stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        normalized = tag.casefold()
        if normalized in _DANGEROUS_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif normalized in _TABLE_TAGS or normalized in _CELL_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if tag in _DANGEROUS_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag in _LINE_TAGS:
            self._end_line()
            return
        if tag == "br":
            # Browsers read a stray </br> as a line break.
            self.handle_starttag(tag, [])
            return
        if tag not in self._stack:
            return
        if tag in _TABLE_TAGS:
            self._line_open = self._line_break_due = False
        # OCR HTML is frequently malformed. Close only the currently open
        # matching tag, and discard any unapproved nesting above it.
        while self._stack:
            current = self._stack.pop()
            self.parts.append(f"</{current}>")
            if current == tag:
                break

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if data.strip():
            self._emit_content(escape(data, quote=True))
            self._line_open = True
        else:
            self.parts.append(data)

    def handle_comment(self, _data: str) -> None:
        return

    def handle_decl(self, _decl: str) -> None:
        return


def sanitize_table_html(value: str) -> str:
    """Return a table-only HTML projection with no source attributes."""
    parser = _SafeTableParser()
    try:
        parser.feed(str(value or ""))
        parser.close()
    except Exception:
        # A malformed table is still an OCR quality issue, not a reason to
        # expose parser details or pass through the original markup.
        return ""
    while parser._stack:
        parser.parts.append(f"</{parser._stack.pop()}>")
    rendered = "".join(parser.parts)
    return rendered if "<table" in rendered else ""


def _escaped_text(value: str) -> str:
    return escape(str(value or ""), quote=True).replace("\n", "<br>")


def _formula_body(block: TmBlock) -> str:
    return str(block.latex if block.latex is not None else block.text or "").strip()


def _math(latex: str, *, display: bool = False) -> str:
    classes = f"{MATH_CLASS} {MATH_DISPLAY_CLASS}" if display else MATH_CLASS
    return f'<span class="{classes}">{escape(latex.strip(), quote=True)}</span>'


def _has_plain_word(latex: str) -> bool:
    """Whether prose words occur outside LaTeX commands and braced arguments."""
    depth = 0
    for match in _LATEX_TOKEN_RE.finditer(latex):
        token = match.group()
        if token == "{":
            depth += 1
        elif token == "}":
            depth = max(0, depth - 1)
        elif not depth and token not in _FORMULA_WORDS and _WORD_RE.fullmatch(token):
            return True
    return False


def _is_price(latex: str, following: str) -> bool:
    """Whether a ``$`` pair starts at a price, as in ``$5 and $10`` or ``$5-$10``.

    Pairs that do not start with a digit (``X$ and C$``, shell prompts or
    Makefile lines outside a fence) are left as the parser paired them.
    """
    if not latex[:1].isdigit():
        return False
    runs_into_number = following[:1].isdigit() and (latex[-1].isspace() or latex[-1] in "-/")
    return runs_into_number or _has_plain_word(latex)


def _render_plain(value: str) -> str:
    """Render a text span, where ``$$...$$`` is display math and ``\\$`` a dollar."""
    pieces: list[str] = []
    position = 0
    for match in _DISPLAY_MATH_RE.finditer(value):
        pieces.append(_escaped_text(value[position : match.start()].replace("\\$", "$")))
        pieces.append(_math(match.group(1), display=True))
        position = match.end()
    pieces.append(_escaped_text(value[position:].replace("\\$", "$")))
    return "".join(pieces)


def _render_prose(value: str, *, has_spans: bool) -> str:
    """Render source text; formulas are read only where the parser found spans.

    The spans themselves are not reused: the parser pairs every ``$``, so one
    price shifts all later pairs. A price gives up only its own ``$`` here, and
    pairing resumes at the next one.
    """
    if not has_spans:
        return _escaped_text(value)
    pieces: list[str] = []
    text_start = position = 0
    while match := _INLINE_MATH_RE.search(value, position):
        latex = match.group("latex")
        if latex is None:
            position = match.end()
        elif _is_price(latex, value[match.end() : match.end() + 1]):
            position = match.end() - 1
        else:
            pieces.append(_render_plain(value[text_start : match.start()]))
            pieces.append(_math(latex))
            text_start = position = match.end()
    pieces.append(_render_plain(value[text_start:]))
    return "".join(pieces)


def _render_text(block: TmBlock) -> str:
    if block.kind == "equation":
        return _math(_formula_body(block), display=True)
    return _render_prose(block.text, has_spans=bool(block.spans))


def _render_code(value: str) -> str:
    return f"<pre><code>{escape(value, quote=True)}</code></pre>"


def _render_paragraphs(block: TmBlock, tag: str) -> str:
    """Render prose, turning Markdown code fences into code with its indentation."""
    pieces: list[str] = []

    def prose(value: str) -> None:
        value = value.strip("\n")
        if value.strip():
            pieces.append(f"<{tag}>{_render_prose(value, has_spans=bool(block.spans))}</{tag}>")

    position = 0
    for match in _FENCE_RE.finditer(block.text):
        prose(block.text[position : match.start()])
        pieces.append(_render_code(match.group(2).removesuffix("\n")))
        position = match.end()
    prose(block.text[position:])
    return "".join(pieces)


def _joined(values: Iterable[str]) -> str:
    return " ".join(value.strip() for value in values if value.strip())


def _caption(block: TmBlock) -> str:
    return _joined((*block.caption, *block.footnote))


def _figcaption(caption: str) -> str:
    if not caption:
        return ""
    return f'<figcaption class="{DOLLAR_MATH_CLASS}">{escape(caption, quote=True)}</figcaption>'


def _figure_size(box: Box, column_width: float) -> str:
    width = box[2] - box[0]
    share = min(100.0, 100 * width / column_width)
    return (
        f"--tm-reader-figure-share:{share:.1f}%;"
        f"--tm-reader-figure-width:{width * CSS_PIXELS_PER_POINT:.0f}px"
    )


def _render_image(image_url: str, alt: str, box: Box | None, attributes: str = "") -> str:
    """An image that reserves its shape before it loads, when its box is known."""
    size = ""
    if box is not None:
        width, height = (
            max(1, round((end - start) * CSS_PIXELS_PER_POINT))
            for start, end in ((box[0], box[2]), (box[1], box[3]))
        )
        size = f' width="{width}" height="{height}"'
    return (
        f'<img src="{escape(image_url, quote=True)}" alt="{escape(alt, quote=True)}"'
        f'{size} loading="lazy"{attributes}>'
    )


def _render_figure(
    caption: str,
    image_url: str | None,
    *,
    box: Box | None = None,
    column_width: float = 0.0,
) -> str:
    if not image_url and not caption:
        return ""
    image = ""
    if image_url:
        sized = (
            f' class="{FIGURE_SIZE_CLASS}" style="{_figure_size(box, column_width)}"'
            if box is not None and column_width > 0
            else ""
        )
        image = _render_image(image_url, caption, box, sized)
    return f"<figure>{image}{_figcaption(caption)}</figure>"


def _render_figure_group(
    group: FigureGroup,
    members: Sequence[FigureBox],
    blocks: Sequence[TmBlock],
    image_urls: Sequence[str],
    column_width: float,
) -> str:
    """Render the panels of one figure in their printed arrangement.

    The figure's caption sits on whichever panel the parser bound it to; it
    belongs under all of them. Several such captions are separate figures that
    merely share a row, so each stays with its own picture.
    """
    titled = [cell.index for cell in group.cells if members[cell.index].figure_captions]
    shared = _joined(members[titled[0]].figure_captions) if len(titled) == 1 else ""
    cells: list[str] = []
    for position, cell in enumerate(group.cells):
        member = members[cell.index]
        own = _joined(member.panel_captions if shared else member.captions)
        # The entry itself already carries the first block's anchor.
        anchor = (
            f' data-reader-block-id="{escape(blocks[cell.index].block_id, quote=True)}"'
            if position
            else ""
        )
        area = f"{cell.row[0]}/{cell.column[0]}/{cell.row[1]}/{cell.column[1]}"
        image = _render_image(image_urls[cell.index], _joined((own, shared)), member.box)
        cells.append(f'<figure{anchor} style="grid-area:{area}">{image}{_figcaption(own)}</figure>')
    tracks = " ".join(f"minmax(0,{width:.1f}fr)" for width in group.columns)
    style = f"{_figure_size(group.box, column_width)};grid-template-columns:{tracks}"
    return (
        f'<figure><div class="{FIGURE_SIZE_CLASS} {FIGURE_GRID_CLASS}" style="{style}">'
        f"{''.join(cells)}</div>{_figcaption(shared)}</figure>"
    )


def _table_needs_image(block: TmBlock) -> bool:
    """Whether the HTML of a table cannot show everything the table holds."""
    html = block.table_html or ""
    return bool(html.strip()) and (
        _IMAGE_TAG_RE.search(html) is not None or not sanitize_table_html(html)
    )


def _render_block(
    block: TmBlock, image_url: str | None, *, box: Box | None = None, column_width: float = 0.0
) -> str:
    if block.kind in _FURNITURE_KINDS:
        return ""
    if block.kind == "heading":
        level = max(1, min(6, int(block.heading_level or 2)))
        return f"<h{level}>{_render_text(block)}</h{level}>"
    if block.kind == "list":
        items = [item for item in block.text.splitlines() if item.strip()]
        if not items:
            return ""
        rendered = (_render_prose(item, has_spans=bool(block.spans)) for item in items)
        return "<ul>" + "".join(f"<li>{item}</li>" for item in rendered) + "</ul>"
    if block.kind == "code":
        fenced = _FENCE_RE.fullmatch(block.text.strip("\n"))
        return _render_code(fenced.group(2).removesuffix("\n") if fenced else block.text)
    if block.kind in _PICTURE_KINDS:
        return _render_figure(_caption(block), image_url, box=box, column_width=column_width)
    if block.kind == "table":
        caption = _caption(block)
        if image_url:
            return _render_figure(caption, image_url, box=box, column_width=column_width)
        table = sanitize_table_html(block.table_html or "")
        if table:
            return f'<figure>{_figcaption(caption)}<div class="{DOLLAR_MATH_CLASS}">{table}</div></figure>'
        if not block.text.strip():
            return _render_figure(caption, None)
        if block.spans:
            return f"<p>{_render_text(block)}</p>{_render_figure(caption, None)}"
        return (
            f'<p class="{DOLLAR_MATH_CLASS}">{_escaped_text(block.text)}</p>'
            f"{_render_figure(caption, None)}"
        )
    if block.kind == "equation":
        return f"<p>{_render_text(block)}</p>" if _formula_body(block) else ""
    return _render_paragraphs(
        block, "aside" if block.kind in {"aside_text", "page_footnote"} else "p"
    )


def _looks_garbled(value: str) -> bool:
    if not value:
        return False
    if "\ufffd" in value or _CONTROL_RE.search(value):
        return True
    visible = [char for char in value if not char.isspace()]
    if not visible:
        return False
    # Private-use and unassigned characters are a common OCR failure mode. A
    # small amount can be legitimate in a symbol-heavy page, so use a ratio.
    suspicious = sum(1 for char in visible if unicodedata.category(char) in {"Co", "Cn"})
    return suspicious / len(visible) >= MAX_UNKNOWN_GLYPH_RATIO


def _numeric_confidence(block: TmBlock) -> float | None:
    extra = block.source_extra
    for key in ("confidence", "confidence_score", "score"):
        value = extra.get(key) if isinstance(extra, dict) else None
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return float(value)
    return None


def page_quality(page: TmPage) -> str:
    blocks = [block for block in page.blocks if block.kind not in _FURNITURE_KINDS]
    if not blocks:
        return "missing"
    for block in blocks:
        if block.provenance is not None and block.provenance.confidence == "low":
            return "low"
        confidence = _numeric_confidence(block)
        if confidence is not None and (
            not math.isfinite(confidence) or confidence < MIN_REFLOW_CONFIDENCE
        ):
            return "low"
        if _looks_garbled(block.readable_text()):
            return "low"
    return "ok"


def _crop_region(block: TmBlock, page_size: tuple[float, float] | None) -> str | None:
    """The block's box as page fractions, or ``None`` when it cannot be cropped."""
    if block.bbox is None or page_size is None:
        return None
    width, height = page_size
    if width <= 0 or height <= 0:
        return None
    x0, y0, x1, y1 = block.bbox
    values = (
        max(0.0, min(1.0, x0 / width)),
        max(0.0, min(1.0, y0 / height)),
        max(0.0, min(1.0, x1 / width)),
        max(0.0, min(1.0, y1 / height)),
    )
    if values[0] >= values[2] or values[1] >= values[3]:
        return None
    return ",".join(f"{value:.6f}" for value in values)


def _is_placed_picture(block: TmBlock, page_size: tuple[float, float] | None) -> bool:
    return block.kind in _PICTURE_KINDS and _crop_region(block, page_size) is not None


def _page_image_url(
    kb_name: str,
    source_path: str,
    page: int,
    source_hash: str,
    region: str | None,
) -> str:
    from deeptutor.services.workspace.context import workspace_url

    query: dict[str, str] = {
        "source_path": source_path,
        "page": str(page),
        "source_hash": source_hash,
    }
    if region is not None:
        query["region"] = region
    return workspace_url(
        f"/api/knowledge-bases/{quote(kb_name, safe='')}/source-page?{urlencode(query)}"
    )


def render_reflow_page(
    page: TmPage,
    *,
    kb_name: str,
    source_path: str,
    source_hash: str,
    page_size: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Render a validated page into the small public reader response."""
    quality = page_quality(page)
    content = [block for block in page.blocks if block.kind not in _FURNITURE_KINDS]
    column_width = (
        text_column_width([block.bbox for block in content if block.bbox], page_size[0])
        if page_size is not None
        else 0.0
    )

    def crop_url(region: str | None) -> str:
        return _page_image_url(kb_name, source_path, page.page_index + 1, source_hash, region)

    rendered: list[dict[str, str]] = []

    def add(block: TmBlock, html: str) -> None:
        if html:
            rendered.append({"id": block.block_id, "html": html})

    for is_picture, run in groupby(content, key=lambda block: _is_placed_picture(block, page_size)):
        blocks = list(run)
        if is_picture:
            members = [
                FigureBox(block.bbox, (*block.caption, *block.footnote))
                for block in blocks
                if block.bbox is not None
            ]
            urls = [crop_url(_crop_region(block, page_size)) for block in blocks]
            for group in group_figures(members):
                first = blocks[group.cells[0].index]
                if len(group.cells) == 1:
                    url = urls[group.cells[0].index]
                    add(
                        first,
                        _render_block(first, url, box=group.box, column_width=column_width),
                    )
                else:
                    add(first, _render_figure_group(group, members, blocks, urls, column_width))
            continue
        for block in blocks:
            image_url = None
            region = _crop_region(block, page_size)
            table_as_image = block.kind == "table" and _table_needs_image(block)
            if table_as_image and region is None:
                # Part of this table would be missing without any sign of it.
                quality = "low"
            elif table_as_image or block.kind in _PICTURE_KINDS:
                image_url = crop_url(region)
            box = block.bbox if region is not None else None
            add(block, _render_block(block, image_url, box=box, column_width=column_width))
    if not rendered:
        quality = "missing"
    return {"page": page.page_index + 1, "quality": quality, "blocks": rendered}


_PAGE_FILE = TmBlocksPageFile()


def read_tm_blocks_page(path: Path, page_index: int) -> tuple[TmPage, dict[str, str]] | None:
    """Decode only the requested page object of a tm_blocks file.

    ``None`` means the parse has no such usable page. A failed read raises, so
    callers do not mistake it for a page without text.
    """
    found = _PAGE_FILE.read(path, page_index)
    if found is None:
        return None
    payload, source = found
    try:
        page = TmPage.model_validate(payload)
    except ValueError:
        return None
    if page.page_index != page_index or any(
        block.block_id != f"p{page_index}-b{order}" for order, block in enumerate(page.blocks)
    ):
        return None
    return page, source


class ReflowPageReader:
    """Small, thread-safe LRU scoped to the library, parse artifact and page."""

    def __init__(self, *, max_entries: int = PAGE_CACHE_SIZE) -> None:
        self.max_entries = max(1, int(max_entries))
        self._pages: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _copy(result: dict[str, Any]) -> dict[str, Any]:
        return {**result, "blocks": [dict(block) for block in result["blocks"]]}

    def read(
        self,
        *,
        kb_name: str,
        source_path: str,
        page: int,
        storage_dir: Path,
        cache_root: Path,
        source_file_path: Path,
    ) -> dict[str, Any]:
        from deeptutor.knowledge.document_registry import document_id_for_path
        from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
            read_parse_signatures,
        )
        from deeptutor.services.rag.source_pages import parse_artifacts_dir
        from deeptutor.services.rag.source_visuals import _SOURCE_DIGESTS
        from deeptutor.services.workspace.context import current_workspace_id
        from deeptutor.utils import pdf_backend

        if page < 1:
            raise ReflowPageError("page must be positive")
        missing = {"page": page, "quality": "missing", "blocks": []}
        library_dir = next(
            (parent.parent for parent in source_file_path.parents if parent.name == "raw"),
            None,
        )
        if library_dir is None:
            return missing
        parse_dir = parse_artifacts_dir(library_dir)
        signature = read_parse_signatures(parse_dir).get(
            document_id_for_path(library_dir / "metadata.json", source_path)
        )
        if not signature:
            return missing
        source_hash = signature.get("source_digest", "")
        parser_signature = signature.get("parser_signature", "")
        if not re.fullmatch(r"[0-9a-f]{64}", source_hash) or not parser_signature:
            return missing
        # Source replacement must invalidate text just as it invalidates the
        # source-page crop; the digest helper hashes only on stat changes.
        if _SOURCE_DIGESTS.digest(source_file_path) != source_hash:
            return missing
        artifact = OcrAdapterRegistry.find_cached(
            cache_root, source_hash, signature.get("engine"), parser_signature
        )
        if artifact is None:
            return missing
        stamp = artifact.stat()
        key = (
            str(parse_dir.resolve()),
            str(artifact.resolve()),
            stamp.st_mtime_ns,
            stamp.st_size,
            parser_signature,
            signature.get("engine"),
            current_workspace_id(),
            kb_name,
            source_path,
            page,
        )
        with self._lock:
            cached = self._pages.get(key)
            if cached is not None:
                self._pages.move_to_end(key)
                return self._copy(cached)
        found = read_tm_blocks_page(artifact, page - 1)
        if found is None:
            return missing
        tm_page, source = found
        if (
            source.get("source_hash") != source_hash
            or source.get("parser_signature") != parser_signature
            or source.get("engine") != signature.get("engine")
        ):
            return missing
        _count, page_size = pdf_backend.page_info(source_file_path, page - 1)
        if page_size is None:
            return missing
        result = render_reflow_page(
            tm_page,
            kb_name=kb_name,
            source_path=source_path,
            source_hash=source_hash,
            page_size=page_size,
        )
        if sum(len(block["html"]) for block in result["blocks"]) > MAX_CACHED_PAGE_CHARS:
            return result
        with self._lock:
            self._pages[key] = result
            self._pages.move_to_end(key)
            while len(self._pages) > self.max_entries:
                self._pages.popitem(last=False)
        return self._copy(result)


_DEFAULT_READER = ReflowPageReader()


def read_reflow_page(
    *,
    kb_name: str,
    source_path: str,
    page: int,
    storage_dir: Path,
    cache_root: Path,
    source_file_path: Path,
) -> dict[str, Any]:
    """Read one page through the process-local bounded cache."""
    return _DEFAULT_READER.read(
        kb_name=kb_name,
        source_path=source_path,
        page=page,
        storage_dir=storage_dir,
        cache_root=cache_root,
        source_file_path=source_file_path,
    )


__all__ = [
    "MIN_REFLOW_CONFIDENCE",
    "PAGE_CACHE_SIZE",
    "ReflowPageError",
    "ReflowPageReader",
    "page_quality",
    "read_reflow_page",
    "read_tm_blocks_page",
    "render_reflow_page",
    "sanitize_table_html",
]
