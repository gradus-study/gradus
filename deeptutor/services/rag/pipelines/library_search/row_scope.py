"""Hard row filter for text and figure retrieval: caller exclusions and optional page window.

``RowScope`` is applied to every candidate row (FTS rows, pooled candidates, windows, final sources, figures).
Page indexes are 0-based physical page indexes of the document, the ``page_index`` of the OCR run and of the
``chunks`` table. A row is blocked when

- its ``document_key`` is in ``exclude_documents`` (caller exclusions);
- any of its pages lies in one of the ``exclude_pages`` ranges of its document, or its document has such ranges and
  the row's pages are unknown;
- ``documents`` is set and its ``document_key`` is not in it;
- ``page_bounds`` is set and not every page of the row is a page of that document inside the bounds (a row
  without a page index, such as a section-located chunk, is outside).

The pages of a row are its ``page_index`` plus, for a window, every member page: members listed in ``members`` /
``_window_members`` are judged one by one, and ``pages`` / ``window_pages`` (1-based page numbers, ``page_index``
+ 1) are converted. A window that names members (``window_of``) without any page information is treated as having
unknown pages. The pipeline also filters neighbour chunks before windows or fragment merges are built, and the
endpoint filters the returned rows again.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


def _field(row: Any, name: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdecimal():
        return int(value.strip())
    return None


_MEMBER_FIELDS = ("members", "_window_members")
#: 1-based page numbers of a window's members (``page_index`` + 1).
_WINDOW_PAGE_FIELDS = ("pages", "window_pages")


def _pages(row: Any) -> tuple[set[int], bool]:
    """``(page indexes of the row, complete)``. ``complete`` is False when the row is a window whose member pages
    are not all known."""
    pages: set[int] = set()
    own = _int(_field(row, "page_index"))
    if own is not None:
        pages.add(own)
    window_pages_known = False
    for name in _WINDOW_PAGE_FIELDS:
        values = _field(row, name)
        if isinstance(values, (list, tuple)) and values:
            converted = [_int(value) for value in values]
            if any(value is None or value < 1 for value in converted):
                return pages, False
            pages.update(value - 1 for value in converted if value is not None)
            window_pages_known = True
    members_known = any(
        isinstance(_field(row, name), (list, tuple)) and _field(row, name)
        for name in _MEMBER_FIELDS
    )
    window_of = _field(row, "window_of")
    is_window = isinstance(window_of, (list, tuple)) and bool(window_of)
    complete = not is_window or window_pages_known or members_known
    return pages, complete


@dataclass(frozen=True)
class PageBounds:
    document_key: str
    start: int | None = None
    end: int | None = None

    def contains(self, document_key: str, page: int | None) -> bool:
        if document_key != self.document_key or page is None:
            return False
        if self.start is not None and page < self.start:
            return False
        return not (self.end is not None and page > self.end)


@dataclass(frozen=True)
class RowScope:
    exclude_documents: frozenset[str] = frozenset()
    exclude_pages: Mapping[str, tuple[tuple[int, int], ...]] = field(default_factory=dict)
    documents: frozenset[str] | None = None
    page_bounds: PageBounds | None = None

    @property
    def is_empty(self) -> bool:
        return (
            not self.exclude_documents
            and not any(self.exclude_pages.values())
            and self.documents is None
            and self.page_bounds is None
        )

    def blocks(self, row: Any) -> bool:
        for name in _MEMBER_FIELDS:
            members = _field(row, name)
            if isinstance(members, (list, tuple)) and any(
                isinstance(member, Mapping) and self.blocks(member) for member in members
            ):
                return True
        document_key = str(_field(row, "document_key") or "")
        if document_key and document_key in self.exclude_documents:
            return True
        pages, complete = _pages(row)
        ranges = self.exclude_pages.get(document_key, ())
        if ranges:
            if not pages or not complete:
                return True  # fail closed: the row cannot be placed outside the answer pages
            if any(start <= page <= end for page in pages for start, end in ranges):
                return True
        if self.documents is not None and document_key not in self.documents:
            return True
        if self.page_bounds is None:
            return False
        if not pages or not complete:
            return True
        return not all(self.page_bounds.contains(document_key, page) for page in pages)

    def keep(self, rows: Iterable[Any]) -> list[Any]:
        return [row for row in rows if not self.blocks(row)]

    def merged(self, other: RowScope | None) -> RowScope:
        """Both filters at once (exclusions unite; an allow-list or page window comes from whichever sets it)."""
        if other is None:
            return self
        pages: dict[str, tuple[tuple[int, int], ...]] = dict(self.exclude_pages)
        for key, ranges in other.exclude_pages.items():
            pages[key] = tuple(sorted({*pages.get(key, ()), *ranges}))
        documents = (
            self.documents
            if other.documents is None
            else (other.documents if self.documents is None else self.documents & other.documents)
        )
        return RowScope(
            exclude_documents=self.exclude_documents | other.exclude_documents,
            exclude_pages=pages,
            documents=documents,
            page_bounds=other.page_bounds or self.page_bounds,
        )

__all__ = ["PageBounds", "RowScope"]
