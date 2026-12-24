# Modified by the Gradus project, 2026.
"""Split Markdown into heading-addressable evidence blocks."""

from __future__ import annotations

from dataclasses import dataclass
import re

SECTION_TARGET_CHARS = 2800
SECTION_HARD_CHARS = 4200

_MD_HEADING = re.compile(r"^\s{0,3}(?P<marks>#{1,6})\s+(?P<title>.+?)\s*#*\s*$")
_MD_FENCE = re.compile(r"^\s{0,3}(?P<marker>`{3,}|~{3,})(?P<info>.*)$")


@dataclass(frozen=True, slots=True)
class MarkdownOutlineEntry:
    """The heading label attached to one evidence block."""

    locator: int
    title: str
    level: int = 1

    def to_dict(self) -> dict[str, object]:
        return {
            "locator": self.locator,
            "title": self.title,
            "level": self.level,
            "synthesised": False,
            "source_href": "",
            "source_anchor": "",
        }


def split_markdown_by_headings(
    text: str,
) -> tuple[tuple[str, ...], tuple[MarkdownOutlineEntry, ...]]:
    """Cut Markdown at headings while ignoring headings inside fenced code."""
    normalised = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalised:
        return (), ()

    boundaries: list[tuple[int, int, str]] = []
    fence_marker = ""
    offset = 0
    for line in normalised.splitlines(keepends=True):
        fence = _MD_FENCE.match(line.rstrip("\n"))
        if fence:
            marker, info = fence.group("marker"), fence.group("info")
            if not fence_marker:
                if not (marker[0] == "`" and "`" in info):
                    fence_marker = marker
                    offset += len(line)
                    continue
            elif (
                marker[0] == fence_marker[0]
                and len(marker) >= len(fence_marker)
                and not info.strip()
            ):
                fence_marker = ""
                offset += len(line)
                continue
        if not fence_marker:
            heading = _MD_HEADING.match(line.rstrip("\n"))
            if heading:
                title = _clean_heading_title(heading.group("title"))
                if title:
                    boundaries.append((offset, len(heading.group("marks")), title))
        offset += len(line)

    if len(boundaries) < 2:
        return _split_into_sections(normalised), ()

    units: list[str] = []
    outline: list[MarkdownOutlineEntry] = []
    for index, (start, level, title) in enumerate(boundaries):
        end = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(normalised)
        section_start = 0 if index == 0 else start
        for piece in _split_into_sections(normalised[section_start:end]):
            units.append(piece)
            outline.append(MarkdownOutlineEntry(locator=len(units), title=title, level=level))
    return tuple(units), tuple(outline)


def _split_into_sections(text: str) -> tuple[str, ...]:
    normalised = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalised:
        return ()

    sections: list[str] = []
    buffer: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal size
        if buffer:
            joined = "\n\n".join(buffer).strip()
            if joined:
                sections.append(joined)
            buffer.clear()
            size = 0

    for paragraph in normalised.split("\n\n"):
        block = paragraph.strip()
        if not block:
            continue
        for piece in _hard_split(block, SECTION_HARD_CHARS):
            buffer.append(piece)
            size += len(piece)
            if size >= SECTION_TARGET_CHARS:
                flush()
    flush()
    return tuple(sections)


def _clean_heading_title(title: str) -> str:
    clean = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", title)
    return re.sub(r"[*`_~]", "", clean).strip()


def _hard_split(block: str, limit: int) -> list[str]:
    pieces: list[str] = []
    remaining = block
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind(" ")
        if cut < limit // 2:
            cut = limit
        pieces.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        pieces.append(remaining)
    return [piece for piece in pieces if piece]
