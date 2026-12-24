# MIT-licensed project file (not derived from DeepTutor sources).
"""Work out which pictures of a page are printed side by side, from their boxes.

The parser returns every panel of a figure as its own block and hangs the
figure's caption on one of them. This module recovers the printed arrangement:
which blocks form one group, the grid they sit in, and how much of the text
column they fill. It knows nothing about HTML.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re

Box = tuple[float, float, float, float]

#: A caption line printed between two figures needs at least this much height
#: (PDF points); panels of one figure usually sit closer together.
CAPTION_GAP = 10.0
#: Boxes are detected, not drawn: edges this close count as the same line.
EDGE_TOLERANCE = 0.02
OVERLAP_TOLERANCE = 0.1
#: A page that holds only a narrow figure says nothing about its text column,
#: which on real book pages is never narrower than this share of the page.
MIN_TEXT_COLUMN_SHARE = 0.6

# "(a)", "（b）", "a.", "(a) Quantizer": the name of one panel, not of a figure.
_PANEL_LABEL_RE = re.compile(r"\s*(?:[(（]\s*\w{1,3}\s*[)）]|[A-Za-z]\s*[.、)）](?=\s|$))")


@dataclass(frozen=True, slots=True)
class FigureBox:
    """One picture block: its place on the page and the captions bound to it."""

    box: Box
    captions: tuple[str, ...] = ()

    @property
    def panel_captions(self) -> tuple[str, ...]:
        return tuple(text for text in self.captions if _PANEL_LABEL_RE.match(text))

    @property
    def figure_captions(self) -> tuple[str, ...]:
        return tuple(text for text in self.captions if not _PANEL_LABEL_RE.match(text))


@dataclass(frozen=True, slots=True)
class Cell:
    """Grid lines of one member, one-based with an exclusive end, as in CSS."""

    index: int
    column: tuple[int, int]
    row: tuple[int, int]


@dataclass(frozen=True, slots=True)
class FigureGroup:
    """Pictures shown together. ``cells`` is in reading order, row by row."""

    box: Box
    columns: tuple[float, ...]
    cells: tuple[Cell, ...]

    @property
    def width(self) -> float:
        return self.box[2] - self.box[0]


def _union(boxes: Sequence[Box]) -> Box:
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _overlap(a: tuple[float, float], b: tuple[float, float]) -> bool:
    """Whether two intervals share more than detection noise."""
    shared = min(a[1], b[1]) - max(a[0], b[0])
    return shared > OVERLAP_TOLERANCE * min(a[1] - a[0], b[1] - b[0])


def _bands(boxes: Sequence[Box]) -> list[list[int]]:
    """Indexes of the boxes that start in each printed row, top to bottom."""
    bands: list[list[int]] = []
    for index in sorted(range(len(boxes)), key=lambda item: (boxes[item][1], boxes[item][0])):
        top, bottom = boxes[index][1], boxes[index][3]
        if bands and all(_overlap((top, bottom), boxes[i][1::2]) for i in bands[-1]):
            bands[-1].append(index)
        else:
            bands.append([index])
    return bands


def _split_figures(members: Sequence[FigureBox]) -> list[list[int]]:
    """Cut a run of pictures where one figure ends and the next begins."""
    bands = _bands([member.box for member in members])
    groups: list[list[int]] = [[]]
    for band, following in zip(bands, [*bands[1:], None], strict=True):
        groups[-1].extend(band)
        if following is None:
            break
        above = _union([members[i].box for i in groups[-1]])
        below = _union([members[i].box for i in following])
        gap = below[1] - above[3]
        captioned = any(members[i].figure_captions for i in band)
        captioned_next = any(members[i].figure_captions for i in following)
        # Without room for a line below it, the caption was printed elsewhere
        # and says nothing about where the figure ends.
        ended = captioned and (gap >= CAPTION_GAP or (gap >= 0 and captioned_next))
        # A picture in the margin is no panel of the figure printed below it.
        beside = gap >= 0 and not _overlap((above[0], above[2]), (below[0], below[2]))
        if ended or beside:
            groups.append([])
    return groups


def _columns(boxes: Sequence[Box], tolerance: float) -> list[float]:
    """Distinct vertical edges; the space between two is a track or a gutter."""
    clusters: list[list[float]] = []
    for edge in sorted(edge for box in boxes for edge in (box[0], box[2])):
        if clusters and edge - clusters[-1][0] <= tolerance:
            clusters[-1].append(edge)
        else:
            clusters.append([edge])
    return [sum(cluster) / len(cluster) for cluster in clusters]


def _grid(indexes: Sequence[int], members: Sequence[FigureBox]) -> FigureGroup | None:
    """The grid of one figure, or ``None`` when its boxes do not form one."""
    boxes = [members[index].box for index in indexes]
    union = _union(boxes)
    lines = _columns(boxes, EDGE_TOLERANCE * (union[2] - union[0]))
    bands = _bands(boxes)
    tops = [min(boxes[i][1] for i in band) for band in bands]

    def line(edge: float) -> int:
        return min(range(len(lines)), key=lambda item: abs(lines[item] - edge)) + 1

    cells: list[Cell] = []
    for start, band in enumerate(bands):
        for i in sorted(band, key=lambda item: boxes[item][0]):
            x0, y0, x1, y1 = boxes[i]
            end = start + 1
            # A tall picture stands beside every row that starts along it.
            while end < len(bands) and y1 - tops[end] > OVERLAP_TOLERANCE * (y1 - y0):
                end += 1
            column = (line(x0), line(x1))
            if column[0] >= column[1]:
                return None
            cells.append(Cell(indexes[i], column, (start + 1, end + 1)))
    for at, cell in enumerate(cells):
        for other in cells[at + 1 :]:
            if (
                cell.column[0] < other.column[1]
                and other.column[0] < cell.column[1]
                and cell.row[0] < other.row[1]
                and other.row[0] < cell.row[1]
            ):
                return None
    columns = tuple(right - left for left, right in zip(lines, lines[1:], strict=False))
    return FigureGroup(box=union, columns=columns, cells=tuple(cells))


def _single(index: int, box: Box) -> FigureGroup:
    return FigureGroup(box=box, columns=(box[2] - box[0],), cells=(Cell(index, (1, 2), (1, 2)),))


def group_figures(members: Sequence[FigureBox]) -> list[FigureGroup]:
    """Arrange consecutive pictures of one page as they were printed.

    Every member appears in exactly one group. Boxes that overlap so much that
    no grid can hold them stay separate, in reading order.
    """
    groups: list[FigureGroup] = []
    for indexes in _split_figures(members) if members else []:
        grid = _grid(indexes, members)
        if grid is not None:
            groups.append(grid)
        else:
            groups.extend(_single(index, members[index].box) for index in sorted(indexes))
    return groups


def text_column_width(boxes: Sequence[Box], page_width: float) -> float:
    """The width a page's content fills, against which pictures are sized."""
    used = _union(boxes) if boxes else (0.0, 0.0, 0.0, 0.0)
    return max(used[2] - used[0], MIN_TEXT_COLUMN_SHARE * page_width)


__all__ = ["Box", "Cell", "FigureBox", "FigureGroup", "group_figures", "text_column_width"]
