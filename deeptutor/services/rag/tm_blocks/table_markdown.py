"""Render one HTML table as Markdown for the writer-facing chunk text."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
import re

_LAYOUT = re.compile(r"\s+")
_MAX_SPAN = 50


class _HtmlTableScanner(HTMLParser):
    """Collect the caption and cells of the first top-level table.

    Attribute parsing stays local to this class so no global state leaks
    between conversions. A row or cell that is never closed is closed
    implicitly at the next start/end tag, which matches browser behaviour for
    optional end tags.
    """

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self._line_starts = [0]
        for index, char in enumerate(source):
            if char == "\n":
                self._line_starts.append(index + 1)
        self.rows: list[list[tuple[str, int, int]]] = []
        self.row_starts: list[int] = []
        self.table_end = 0
        self.caption = ""
        self.malformed = False
        self.outside_text = False
        self.seen = False
        self.closed = False
        self._depth = 0
        self._row: list[tuple[str, int, int]] | None = None
        self._row_start = 0
        self._cell: list[str] | None = None
        self._span = (1, 1)
        self._caption_parts: list[str] | None = None

    def _at(self) -> int:
        line, column = self.getpos()
        return self._line_starts[line - 1] + column

    @staticmethod
    def _attr_span(value: str | None) -> int:
        digits = "".join(char for char in str(value or "") if char.isdigit())
        if not digits:
            return 1
        return min(_MAX_SPAN, max(1, int(digits)))

    def _finish_cell(self) -> None:
        if self._cell is None:
            return
        if self._row is None:
            self.malformed = True
        else:
            self._row.append(("".join(self._cell), self._span[0], self._span[1]))
        self._cell = None
        self._span = (1, 1)

    def _finish_row(self) -> None:
        self._finish_cell()
        if self._row is None:
            return
        if self._row:
            self.rows.append(self._row)
            self.row_starts.append(self._row_start)
        self._row = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if name == "table":
            if self.seen:
                self.malformed = True
                self._depth += 1
            else:
                self.seen = True
                self._depth = 1
            return
        if not self.seen or self.closed or self._depth > 1:
            if self.seen and self._depth > 1:
                self.malformed = True
            return
        if name == "caption":
            self._caption_parts = []
        elif name == "tr":
            self._finish_row()
            self._row = []
            self._row_start = self._at()
        elif name in {"td", "th"}:
            self._finish_cell()
            if self._row is None:
                self.malformed = True
                self._row = []
            attributes = {key.lower(): value for key, value in attrs}
            self._cell = []
            self._span = (
                self._attr_span(attributes.get("rowspan")),
                self._attr_span(attributes.get("colspan")),
            )
        elif name == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name == "table":
            if not self.seen:
                return
            if self._depth == 1:
                if self._caption_parts is not None:
                    self.caption = "".join(self._caption_parts)
                    self._caption_parts = None
                self._finish_row()
                self.table_end = self._at() + len("</table")
                self.closed = True
            self._depth = max(0, self._depth - 1)
            return
        if not self.seen or self.closed or self._depth > 1:
            return
        if name == "caption":
            if self._caption_parts is not None:
                self.caption = "".join(self._caption_parts)
                self._caption_parts = None
        elif name == "tr":
            self._finish_row()
        elif name in {"td", "th"}:
            self._finish_cell()

    def handle_data(self, data: str) -> None:
        if self._caption_parts is not None:
            self._caption_parts.append(data)
        elif self._cell is not None:
            self._cell.append(data)
        elif data.strip():
            # Text that sits outside every cell (before or after the
            # ``<table>``, or loose inside it) is not represented in the grid
            # but does fall inside the range the caller replaces, so remember
            # it and decline to convert instead of dropping it.
            self.outside_text = True


@dataclass(frozen=True, slots=True)
class TableMarkdown:
    """A rendered table plus row offsets into the source HTML.

    ``rows`` holds ``(start, end, line)`` where ``start``/``end`` bound the
    ``<tr>`` markup that produced the line, so one chunk can show only the rows
    its slice covers while still repeating the header.
    """

    caption: str
    header: str
    separator: str
    rows: tuple[tuple[int, int, str], ...]

    def full(self) -> str:
        """Return the whole table, caption first."""
        lines = [self.header, self.separator, *(line for _s, _e, line in self.rows)]
        if self.caption:
            lines.insert(0, self.caption)
        return "\n".join(lines)

    def slice(self, start: int, end: int) -> str:
        """Return the header and every row overlapping ``[start, end)``.

        The result is empty when no data row overlaps. Callers must keep their
        plain slice for that range: a chunk can clip the table down to its
        caption or closing markup, and replacing that with nothing would drop
        text the writer still needs.
        """
        selected = [
            line
            for row_start, row_end, line in self.rows
            if row_start < end and start < row_end
        ]
        if not selected:
            return ""
        lines = [self.header, self.separator, *selected]
        if self.caption:
            lines.insert(0, self.caption)
        return "\n".join(lines)


class HtmlTableToMarkdown:
    """Convert one HTML table into a Markdown table, or return ``None``.

    Behaviour, all documented because the writer prompt depends on it:

    * ``rowspan``/``colspan`` cells repeat their value in every grid position
      the span covers, so a merged cell is visible in each row/column it owns.
    * Cell text loses its inner tags, collapses whitespace, and escapes ``|``
      as ``\\|`` so the Markdown cell boundary stays unambiguous.
    * A caption (the caller's ``caption``, else the HTML ``<caption>``) is one
      plain line above the table.
    * Whitespace before ``<table>`` is ignored, and every offset reported by
      :meth:`parts` is relative to the tag, not to that whitespace.
    * ``None`` means "not convertible": no ``<table>``, an unclosed or nested
      table, a cell outside a row, text outside the ``<table>`` element, no
      rows, a header with no data row below it, a single cell, or a row wider
      than the first row after span expansion. Shorter rows are padded with
      empty cells; the caller then keeps today's plain text.
    """

    name = "table_markdown"
    version = "1"

    def render(self, table_html: str, *, caption: str = "") -> str | None:
        """Return the Markdown table, or ``None`` when the input is unusable."""
        parts = self.parts(table_html, caption=caption)
        return None if parts is None else parts.full()

    def parts(self, table_html: str, *, caption: str = "") -> TableMarkdown | None:
        """Return the table split into caption/header/rows, or ``None``."""
        raw = str(table_html or "")
        # Parse from the ``<table>`` tag on, so every offset this class reports
        # is relative to the tag rather than to whitespace the parser left in
        # front of it.
        source = raw[self.leading_space(raw):]
        scanner = _HtmlTableScanner(source)
        try:
            scanner.feed(source)
            scanner.close()
        except Exception:  # HTMLParser is lenient; keep the caller safe anyway.
            return None
        if not scanner.seen or not scanner.closed:
            return None
        if scanner.malformed or scanner.outside_text or not scanner.rows:
            return None
        grid = self._expand(scanner.rows)
        if len(grid) < 2:
            # A header-only table has no data rows to render, and a 1x1 table
            # is not tabular. Either way plain text keeps the content.
            return None
        width = len(grid[0])
        if not width or any(len(row) > width for row in grid):
            return None
        grid = [row + [""] * (width - len(row)) for row in grid]
        title = self._clean(caption) or self._clean(scanner.caption)
        bounds = [
            (
                scanner.row_starts[index],
                scanner.row_starts[index + 1]
                if index + 1 < len(scanner.row_starts)
                else scanner.table_end,
                self._line(row),
            )
            for index, row in enumerate(grid)
        ]
        return TableMarkdown(
            caption=title,
            header=self._line(grid[0]),
            separator="| " + " | ".join("---" for _ in range(width)) + " |",
            rows=tuple(bounds[1:]),
        )

    def _expand(self, rows: list[list[tuple[str, int, int]]]) -> list[list[str]]:
        """Place span values into a rectangular grid of repeated cell text."""
        grid: list[list[str]] = []
        carry: dict[int, tuple[str, int]] = {}
        for cells in rows:
            row: list[str] = []
            queue = list(cells)
            column = 0
            while queue or any(key >= column for key in carry):
                if column in carry:
                    value, remaining = carry[column]
                    row.append(value)
                    if remaining <= 1:
                        del carry[column]
                    else:
                        carry[column] = (value, remaining - 1)
                elif queue:
                    value, rowspan, colspan = queue.pop(0)
                    row.extend([value] * colspan)
                    for offset in range(colspan):
                        # A new cell that covers a pending span from an earlier
                        # row wins; the overlapping mark-up is not per spec.
                        carry.pop(column + offset, None)
                        if rowspan > 1:
                            carry[column + offset] = (value, rowspan - 1)
                    column += colspan
                    continue
                else:
                    row.append("")
                column += 1
            grid.append(row)
        return grid

    def _clean(self, value: str) -> str:
        return _LAYOUT.sub(" ", str(value or "")).strip()

    def _line(self, cells: list[str]) -> str:
        values = [self._clean(cell).replace("|", "\\|") for cell in cells]
        return "| " + " | ".join(values) + " |"

    @staticmethod
    def leading_space(table_html: str) -> int:
        """Return how many leading whitespace characters sit before ``<table>``.

        Callers that index the converted table inside a larger page text need
        the same offset this class drops before parsing.
        """
        source = str(table_html or "")
        return len(source) - len(source.lstrip())


__all__ = ["HtmlTableToMarkdown", "TableMarkdown"]
