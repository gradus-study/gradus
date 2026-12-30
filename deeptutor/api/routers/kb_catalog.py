"""Book catalogue API (``/api/kb-catalog``), and where the caller stopped reading each book."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from deeptutor.services.kb_catalog.books import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    BookCatalog,
    BookItem,
    CatalogRequest,
    CatalogResult,
    UnknownLibrary,
)
from deeptutor.services.kb_catalog.reading import ReadingPosition, ReadingPositions

logger = logging.getLogger(__name__)

DisciplineValue = Literal[
    "math",
    "cs",
    "engineering",
    "physics",
    "chemistry",
    "medical",
    "unknown",
]
KindValue = Literal["book", "manual", "note", "paper", "other", "unknown"]
OcrStateValue = Literal["queued", "running", "failed", "partial", "done", "excluded"]
SortValue = Literal["library", "title", "recent", "relevance"]


class OcrStatusModel(BaseModel):
    """One book's OCR status; ``error``/``attempts`` are admin-only values."""

    model_config = ConfigDict(extra="forbid")

    state: OcrStateValue
    gap_pages: list[int] | None = None
    updated_at: float | None = None
    error: str | None = None
    attempts: int | None = None


class CatalogBookModel(BaseModel):
    """One catalogue row.

    Never carries upload refs, paths, tags or body text. `sha256` is the
    digest the KB already records for the file, exposed to every reader of that
    KB so the page can join the incremental OCR queue row.
    """

    model_config = ConfigDict(extra="forbid")

    book_id: str
    kb_id: str
    kb_name: str
    kb_source: Literal["admin", "user"]
    document_id: str | None = None
    document_key: str | None
    file_name: str
    sha256: str | None = None
    title: str
    display_label: str | None = None
    subtitle: str | None = None
    authors: list[str] = Field(default_factory=list)
    authors_et_al: bool = False
    translators: list[str] = Field(default_factory=list)
    edition: str | None = None
    year: int | str | None = None
    publisher: str | None = None
    isbn: str | None = None
    kind: str = "unknown"
    language: str | None = None
    discipline: str = "unknown"
    size: int | None = None
    modified: float | None = None
    page_count: int | None = None
    has_text_layer: bool | None = None
    ocr: OcrStatusModel
    indexed: bool | None = None

    @classmethod
    def from_item(cls, item: BookItem, *, is_admin: bool) -> CatalogBookModel:
        return cls(
            book_id=item.book_id,
            kb_id=item.kb_id,
            kb_name=item.kb_name,
            kb_source=item.kb_source,  # type: ignore[arg-type]
            document_id=item.document_id,
            document_key=item.document_key,
            file_name=item.file_name,
            sha256=item.sha256 or None,
            title=item.title,
            display_label=item.display_label,
            subtitle=item.subtitle,
            authors=list(item.authors),
            authors_et_al=item.authors_et_al,
            translators=list(item.translators),
            edition=item.edition,
            year=item.year,
            publisher=item.publisher,
            isbn=item.isbn,
            kind=item.kind,
            language=item.language,
            discipline=item.discipline,
            size=item.size,
            modified=item.modified,
            page_count=item.page_count,
            has_text_layer=item.has_text_layer,
            ocr=OcrStatusModel(
                state=item.ocr_state,  # type: ignore[arg-type]
                gap_pages=list(item.gap_pages) or None,
                updated_at=item.ocr_updated_at,
                error=item.ocr_error if is_admin else None,
                attempts=item.ocr_attempts if is_admin else None,
            ),
            indexed=item.indexed,
        )


class LibraryOcrCountsModel(BaseModel):
    """How many books in a library sit in each OCR state."""

    model_config = ConfigDict(extra="forbid")

    done: int = 0
    partial: int = 0
    queued: int = 0
    running: int = 0
    failed: int = 0


class LibrarySummaryModel(BaseModel):
    """One library tab: identity plus book and OCR counts."""

    model_config = ConfigDict(extra="forbid")

    kb_id: str
    name: str
    source: Literal["admin", "user"]
    read_only: bool
    available: bool
    book_count: int
    ocr: LibraryOcrCountsModel


class DisciplineFacetModel(BaseModel):
    """A parent discipline and how many books carry it."""

    model_config = ConfigDict(extra="forbid")

    value: str
    count: int


class CatalogResponse(BaseModel):
    """The catalogue page plus the facets the library tabs and filters need."""

    model_config = ConfigDict(extra="forbid")

    total: int
    offset: int
    limit: int
    items: list[CatalogBookModel]
    libraries: list[LibrarySummaryModel]
    disciplines: list[DisciplineFacetModel]

    @classmethod
    def from_result(cls, result: CatalogResult, *, is_admin: bool) -> CatalogResponse:
        return cls(
            total=result.total,
            offset=result.offset,
            limit=result.limit,
            items=[CatalogBookModel.from_item(item, is_admin=is_admin) for item in result.items],
            libraries=[
                LibrarySummaryModel(
                    kb_id=library.kb_id,
                    name=library.name,
                    source=library.source,  # type: ignore[arg-type]
                    read_only=library.read_only,
                    available=library.available,
                    book_count=library.book_count,
                    ocr=LibraryOcrCountsModel(**library.ocr_counts),
                )
                for library in result.libraries
            ],
            disciplines=[
                DisciplineFacetModel(value=value, count=count)
                for value, count in result.disciplines
            ],
        )

    @classmethod
    def empty(cls, *, offset: int = 0, limit: int = DEFAULT_LIMIT) -> CatalogResponse:
        return cls(
            total=0,
            offset=offset,
            limit=limit,
            items=[],
            libraries=[],
            disciplines=[],
        )


class ReadingPositionModel(BaseModel):
    """The page the caller last had open in a book.

    ``page`` is the physical page counted from 1. ``read_at`` is when the student
    turned to it, in Unix seconds, not when it was sent.
    """

    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1, le=1_000_000)
    read_at: float = Field(gt=0)

    @classmethod
    def of(cls, position: ReadingPosition) -> ReadingPositionModel:
        return cls(page=position.page, read_at=position.read_at)


class RecentBookModel(BaseModel):
    """One book the caller has read, as the catalogue lists it."""

    model_config = ConfigDict(extra="forbid")

    book: CatalogBookModel
    position: ReadingPositionModel


class RecentBooksResponse(BaseModel):
    """The books the caller read last, newest first."""

    model_config = ConfigDict(extra="forbid")

    books: list[RecentBookModel]


class BookPresenceModel(BaseModel):
    """One exact book's presence and catalogue row, independent of any page.

    ``book`` is the row ``GET /books`` lists for it. It is null when the book is
    not present, and for a waiting upload that a newer one of the same file
    replaced.

    ``book_id`` is computed from the request as it was written; to open the book
    use ``book.book_id``, which can differ.

    ``position`` is where the caller stopped reading, null when nothing is recorded
    or it could not be looked up.
    """

    model_config = ConfigDict(extra="forbid")

    book_id: str
    present: bool
    book: CatalogBookModel | None
    position: ReadingPositionModel | None


class CatalogEndpoint:
    """The routes under ``/api/kb-catalog``."""

    def __init__(self) -> None:
        self.router = APIRouter()
        self.router.add_api_route(
            "/books",
            self.list_books,
            methods=["GET"],
            response_model=CatalogResponse,
            summary="List catalogue books across every readable library",
            description=(
                "Metadata-only catalogue of the books in the libraries the caller may read. "
                "Shared admin libraries are readable by every regular account; write access "
                "stays admin-only. Searching matches title, author, translator, ISBN and file "
                "name — never book text."
            ),
        )
        self.router.add_api_route(
            "/book",
            self.book_presence,
            methods=["GET"],
            response_model=BookPresenceModel,
            summary="Get one catalogue book, or learn that it is gone",
            description=(
                "Answers for one exact library document, not for a page of the catalogue, "
                "with the row the catalogue lists for it and where the caller stopped reading. "
                "A deleted book and a library the "
                "caller cannot see get the same answer. A browser opens a book with it, and "
                "clears a deleted failed upload's tombstone, without having to load every "
                "page of a large library."
            ),
        )
        self.router.add_api_route(
            "/reading",
            self.recent_books,
            methods=["GET"],
            response_model=RecentBooksResponse,
            summary="List the books the caller read last",
            description=(
                "Newest first. A book that is gone or that the caller may no longer read is "
                "left out, and listed again when it is back."
            ),
        )
        self.router.add_api_route(
            "/book/position",
            self.save_position,
            methods=["PUT"],
            response_model=ReadingPositionModel,
            summary="Record the page the caller has open in a book",
            description=(
                "The later `read_at` wins, in whatever order devices send theirs; a time well "
                "ahead of the server's counts as now. Answers with the position that holds. "
                "404 for a book the caller cannot open, 422 for a page past its end."
            ),
        )
        self.router.add_api_route(
            "/book/position",
            self.clear_position,
            methods=["DELETE"],
            status_code=204,
            response_class=Response,
            summary="Take a book off the caller's recent reading",
            description=(
                "Forgets the page as well. Takes `kb_id` and `document_key` as the list gives "
                "them, and succeeds when nothing is recorded."
            ),
        )

    async def list_books(
        self,
        q: Annotated[str | None, Query(max_length=200)] = None,
        kb: Annotated[list[str] | None, Query()] = None,
        discipline: Annotated[list[DisciplineValue] | None, Query()] = None,
        kind: Annotated[list[KindValue] | None, Query()] = None,
        ocr: Annotated[list[OcrStateValue] | None, Query()] = None,
        sort: Annotated[SortValue | None, Query()] = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    ) -> CatalogResponse:
        request = CatalogRequest(
            search=str(q or ""),
            kb_ids=tuple(kb or ()),
            disciplines=tuple(discipline or ()),
            kinds=tuple(kind or ()),
            ocr_states=tuple(ocr or ()),
            sort=str(sort or ""),
            offset=offset,
            limit=limit,
        )
        return await asyncio.to_thread(self._respond, request)

    async def book_presence(
        self,
        kb: Annotated[str, Query(min_length=1)],
        document_key: Annotated[str, Query(min_length=1)],
    ) -> BookPresenceModel:
        return await asyncio.to_thread(self._presence, kb, document_key)

    async def recent_books(
        self, limit: Annotated[int, Query(ge=1, le=50)] = 10
    ) -> RecentBooksResponse:
        return await asyncio.to_thread(self._recent, limit)

    async def save_position(
        self,
        kb: Annotated[str, Query(min_length=1)],
        document_key: Annotated[str, Query(min_length=1)],
        position: ReadingPositionModel,
    ) -> ReadingPositionModel:
        return await asyncio.to_thread(self._save_position, kb, document_key, position)

    async def clear_position(
        self,
        kb: Annotated[str, Query(min_length=1)],
        document_key: Annotated[str, Query(min_length=1)],
    ) -> None:
        await asyncio.to_thread(self._clear_position, kb, document_key)

    @staticmethod
    def _reader() -> ReadingPositions:
        from deeptutor.access.account import get_current_user

        user = get_current_user()
        return ReadingPositions(user_id=str(user.id), is_admin=bool(user.is_admin))

    @staticmethod
    def _recent(limit: int) -> RecentBooksResponse:
        reader = CatalogEndpoint._reader()
        return RecentBooksResponse(
            books=[
                RecentBookModel(
                    book=CatalogBookModel.from_item(row.item, is_admin=reader.is_admin),
                    position=ReadingPositionModel.of(row.position),
                )
                for row in reader.recent(limit)
            ]
        )

    @staticmethod
    def _save_position(
        kb_id: str, document_key: str, position: ReadingPositionModel
    ) -> ReadingPositionModel:
        reader = CatalogEndpoint._reader()
        catalog = BookCatalog(
            is_admin=reader.is_admin, user_id=reader.user_id, request=CatalogRequest()
        )
        _, item = catalog.find(kb_id, document_key)
        if item is None or not item.document_key:
            raise HTTPException(status_code=404, detail="Book not found")
        if item.page_count and position.page > item.page_count:
            raise HTTPException(status_code=422, detail="The book has no such page")
        saved = reader.save(item, page=position.page, read_at=position.read_at)
        return ReadingPositionModel.of(saved)

    @staticmethod
    def _clear_position(kb_id: str, document_key: str) -> None:
        CatalogEndpoint._reader().clear(kb_id, document_key)

    @staticmethod
    def _caller() -> tuple[str, bool] | None:
        from deeptutor.access.account import get_current_user, get_current_user_or_none

        user = get_current_user_or_none()
        if user is None:
            return None
        user = get_current_user()
        return str(user.id), bool(user.is_admin)

    @staticmethod
    def _presence(kb_id: str, document_key: str) -> BookPresenceModel:
        caller = CatalogEndpoint._caller()
        if caller is None:
            return BookPresenceModel(
                book_id=BookCatalog.book_id(kb_id, document_key),
                present=False,
                book=None,
                position=None,
            )
        user_id, is_admin = caller
        catalog = BookCatalog(
            is_admin=is_admin,
            user_id=user_id,
            request=CatalogRequest(),
        )
        present, item = catalog.find(kb_id, document_key)
        position = None
        if item is not None and item.document_key:
            reader = ReadingPositions(user_id=user_id, is_admin=is_admin)
            try:
                position = reader.of(item)
            except (sqlite3.Error, OSError):
                # The book can be read without its position.
                logger.exception("Could not look up a reading position")
        return BookPresenceModel(
            book_id=BookCatalog.book_id(kb_id, document_key),
            present=present,
            book=CatalogBookModel.from_item(item, is_admin=is_admin) if item else None,
            position=ReadingPositionModel.of(position) if position else None,
        )

    @staticmethod
    def _respond(request: CatalogRequest) -> CatalogResponse:
        caller = CatalogEndpoint._caller()
        if caller is None:
            return CatalogResponse.empty(offset=request.offset, limit=request.limit)
        user_id, is_admin = caller
        catalog = BookCatalog(is_admin=is_admin, user_id=user_id, request=request)
        try:
            result = catalog.build()
        except UnknownLibrary:
            raise HTTPException(status_code=404, detail="Knowledge base not found") from None
        return CatalogResponse.from_result(result, is_admin=is_admin)


router = CatalogEndpoint().router
