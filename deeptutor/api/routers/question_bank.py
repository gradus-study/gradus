"""Question-bank administration API. Mounted at ``/api/question-bank``.

Every route is administrator-only (the gate sits on the router, so a route added later inherits it). The routes
register and edit question sources, switch them on and off, report per-source statistics and preview items; the
item preview is the only place a solution leaves the server. Sources come only from deployer-registered books. The
book-exercise index builds its chapter and problem lists in ``qb_exercise_*``; ``qb_items`` stays the item table
that deployer tooling writes through the store's ``upsert_batch``.

Errors use ``{"detail": {"code": "<snake_case>", "message": "..."}}``. A source's licence is plain metadata;
switching it on or off never depends on it.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import re
from typing import Any
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator

from deeptutor.api.routers.auth import require_admin
from deeptutor.learning.exercise_index import ExerciseIndexJobs
from deeptutor.learning.qbank.schema import (
    DISPLAY_MODES,
    PAGE_RANGE_ORIGINS,
    SOURCE_KINDS,
)
from deeptutor.learning.qbank.store import (
    MAX_PAGE_INDEX,
    QuestionBankStore,
    effective_attribution,
    normalize_page_ranges,
    page_ranges_of,
)

router = APIRouter(dependencies=[Depends(require_admin)])

_SOURCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _clean_name(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("name must not be blank")
    return value


def _clean_url(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if value and not re.match(r"^https?://\S+$", value, re.IGNORECASE):
        raise ValueError("url must be empty or start with http:// or https://")
    return value


class _SourceFields(BaseModel):
    """Shared validation: trimmed non-blank name, bounded lengths, http(s)-only urls, page ranges."""

    @field_validator("name", check_fields=False)
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return _clean_name(value)

    @field_validator("url", check_fields=False)
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return _clean_url(value)

    @field_validator("license_url", check_fields=False)
    @classmethod
    def _license_url(cls, value: str | None) -> str | None:
        return _clean_url(value)

    @field_validator("answer_page_index_ranges", check_fields=False)
    @classmethod
    def _ranges(cls, value: list[list[int]] | None) -> list[list[int]] | None:
        return None if value is None else normalize_page_ranges(value)

    @field_validator("answer_page_origin", check_fields=False)
    @classmethod
    def _origin(cls, value: str | None) -> str | None:
        if value is not None and value not in PAGE_RANGE_ORIGINS:
            raise ValueError(f"answer_page_origin must be one of {', '.join(PAGE_RANGE_ORIGINS)}")
        return value

    @field_validator("answer_page_confidence", check_fields=False)
    @classmethod
    def _confidence(cls, value: float | None) -> float | None:
        if value is not None and not 0.0 <= value <= 1.0:
            raise ValueError("answer_page_confidence must be between 0 and 1")
        return value

    @field_validator("printed_page_one_index", check_fields=False)
    @classmethod
    def _printed(cls, value: int | None) -> int | None:
        if value is not None and not 0 <= value < MAX_PAGE_INDEX:
            raise ValueError(f"printed_page_one_index must be between 0 and {MAX_PAGE_INDEX - 1}")
        return value


class ChapterPageRange(BaseModel):
    """One chapter's page span: inclusive, 0-based, like answer_page_index_ranges (the form sends 1-based pages)."""

    chapter_key: str = Field(max_length=200)
    page_index_start: int = Field(ge=0, lt=MAX_PAGE_INDEX)
    page_index_end: int = Field(ge=0, lt=MAX_PAGE_INDEX)
    # auto: recorded by an automatic detection in an earlier release and kept as-is; no automatic detection exists
    # now. manual: entered or corrected by the administrator.
    origin: str = "manual"
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("origin")
    @classmethod
    def _origin(cls, value: str) -> str:
        if value not in PAGE_RANGE_ORIGINS:
            raise ValueError(f"origin must be one of {', '.join(PAGE_RANGE_ORIGINS)}")
        return value

    @field_validator("chapter_key")
    @classmethod
    def _key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("chapter_key must not be blank")
        return value

    @model_validator(mode="after")
    def _ordered(self) -> "ChapterPageRange":
        if self.page_index_start > self.page_index_end:
            raise ValueError("page_index_start must be <= page_index_end")
        return self


class SourceCreate(_SourceFields):
    source_id: str | None = Field(default=None, max_length=64)
    name: str = Field(max_length=200)
    kind: str
    subject: str = Field(default="", max_length=100)
    kb_name: str | None = Field(default=None, max_length=200)
    document_key: str | None = Field(default=None, max_length=200)
    solution_kb_name: str | None = Field(default=None, max_length=200)
    solution_document_key: str | None = Field(default=None, max_length=200)
    # Answer pages inside the question book: inclusive [start, end] pairs of 0-based physical page indexes.
    answer_page_index_ranges: list[list[int]] = Field(default_factory=list)
    # Who entered those pages ('auto' for the importer's detection, 'manual' otherwise) and how sure it was.
    answer_page_origin: str = "manual"
    answer_page_confidence: float | None = None
    # 0-based page index of the PDF page that is printed page 1 (the form's 「印刷第 1 页 = PDF 第 N 页」).
    printed_page_one_index: int | None = None
    # Chapter page spans of the same book; a source without chapters keeps this empty.
    chapter_page_ranges: list[ChapterPageRange] | None = None
    edition: str = Field(default="", max_length=100)
    # Provenance and licence: what the source is, who wrote it and under which terms. All optional metadata.
    url: str = Field(default="", max_length=500)
    license: str = Field(default="", max_length=200)
    license_url: str = Field(default="", max_length=500)
    attribution: str = Field(default="", max_length=500)
    # The question book also prints its own answers (the book picker then searches it for them).
    exercises_include_answers: bool = False
    display_mode: str = "original"


class SourceUpdate(_SourceFields):
    name: str | None = Field(default=None, max_length=200)
    kind: str | None = None
    subject: str | None = Field(default=None, max_length=100)
    kb_name: str | None = Field(default=None, max_length=200)
    document_key: str | None = Field(default=None, max_length=200)
    solution_kb_name: str | None = Field(default=None, max_length=200)
    solution_document_key: str | None = Field(default=None, max_length=200)
    answer_page_index_ranges: list[list[int]] | None = None
    answer_page_origin: str | None = None
    answer_page_confidence: float | None = None
    printed_page_one_index: int | None = None
    chapter_page_ranges: list[ChapterPageRange] | None = None
    edition: str | None = Field(default=None, max_length=100)
    url: str | None = Field(default=None, max_length=500)
    license: str | None = Field(default=None, max_length=200)
    license_url: str | None = Field(default=None, max_length=500)
    attribution: str | None = Field(default=None, max_length=500)
    exercises_include_answers: bool | None = None
    display_mode: str | None = None


class EnabledBody(BaseModel):
    enabled: bool


#: Kinds whose questions come from a book in a knowledge base (the form offers a book picker for these).
BOOK_KINDS = ("textbook", "companion")

_NULLABLE_BINDINGS = ("kb_name", "document_key", "solution_kb_name", "solution_document_key")


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _store() -> QuestionBankStore:
    return QuestionBankStore()


def _kb_manager() -> Any:
    from deeptutor.access.knowledge import admin_kb_manager

    return admin_kb_manager()


#: File types a book can come in; other files in a knowledge base (notes, data, images) are not offered.
BOOK_SUFFIXES = (".pdf", ".epub", ".djvu", ".docx")
#: Editions above this are not editions (years, ISBNs, catalogue numbers).
_MAX_EDITION = 50


def edition_from_text(text: Any) -> str:
    """An edition number written with an explicit marker (第4版, 4th edition, 4e, 4/E), or "".

    A bare number is never an edition: ``2023.pdf`` is a year and ``9787040123456.pdf`` an ISBN.
    """
    from deeptutor.services.rag.book_meta_merge import parse_edition

    raw = str(text or "").strip()
    if not raw or raw.replace(" ", "").isdigit():
        return ""
    number = parse_edition(raw)
    return str(number) if number and 0 < number < _MAX_EDITION else ""


def _book_entry(kb_name: str, document_key: str, bib: dict[str, Any] | None) -> dict[str, Any]:
    """A book the registration form can offer: title, edition and authors from its bibliographic record when one was
    published to ``doc_meta.json``, otherwise read from the file name. ``page_count`` (from the same record) bounds
    the page ranges the form accepts; it is ``None`` when the record does not say."""
    from deeptutor.services.kb_catalog.books import BookCatalog
    from deeptutor.services.rag.bib_label import BibDisplayLabel
    from deeptutor.services.rag.book_meta import clean_filename

    bib = bib if isinstance(bib, dict) else {}
    file_name = document_key.rsplit("/", 1)[-1]
    stem = file_name.rsplit(".", 1)[0]
    cleaned = clean_filename(file_name)
    title = BibDisplayLabel.of(bib, str(cleaned.get("title") or ""))
    number = bib.get("edition_num")
    edition = (
        str(number)
        if isinstance(number, int) and 0 < number < _MAX_EDITION
        else edition_from_text(bib.get("edition")) or edition_from_text(stem)
    )
    authors, authors_et_al = BookCatalog._authors(bib)
    return {
        "kb_name": kb_name,
        "document_key": document_key,
        "title": title or document_key,
        "edition": edition,
        "authors": authors,
        "authors_et_al": authors_et_al,
        "page_count": _bib_page_count(bib),
    }


def _bib_page_count(bib: Any) -> int | None:
    """The book's measured length from its published record, or ``None`` when the record does not say."""
    count = bib.get("page_count") if isinstance(bib, dict) else None
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else None


def _book_page_count(kb_name: str | None, document_key: str | None) -> int | None:
    """The page bound of one bound book, read from the same published record ``/books`` offers.

    ``None`` means no bound: an unbound source, a library that cannot be read, or a book whose length was never
    measured. The form shows the bound only when this returns a number, and the API enforces only that.
    """
    if not kb_name or not document_key:
        return None
    from pathlib import Path

    from deeptutor.services.rag.book_meta_index import BookMetaIndex

    try:
        kb_dir = Path(_kb_manager().get_knowledge_base_path(kb_name))
        bib = BookMetaIndex(kb_dir.parent).get(kb_dir.name, document_key)
    except Exception:  # noqa: BLE001 - an unreadable library must not block saving a source
        return None
    return _bib_page_count(bib)


def _answer_pages_given(include_answers: bool, ranges: list[list[int]] | None) -> None:
    """「答案在这本书里」 needs at least one answer page range: without one the whole book would be read as answers."""
    if include_answers and not ranges:
        raise _error(
            422,
            "answer_pages_required",
            "Answers inside the question book need at least one answer page range",
        )


def _within_book(page_count: int | None, indexes: list[int], what: str) -> None:
    """Refuse a page the book does not have. Indexes are 0-based; the message names the PDF page (1-based)."""
    if page_count is None:
        return
    for index in indexes:
        if index >= page_count:
            raise _error(
                422,
                "pages_beyond_book",
                f"{what}: PDF page {index + 1} is beyond this book's {page_count} pages",
            )


def _answer_confidence(origin: str | None, confidence: float | None) -> float | None:
    """Keep the schema's invariant: a hand-entered range carries no confidence, and a detection with none
    recorded is stored as 0 (no evidence of certainty) so the review badge fires instead of trusting it."""
    if (origin or "manual") != "auto":
        return None
    return 0.0 if confidence is None else confidence


def library_books(manager: Any) -> list[dict[str, Any]]:
    """Every book file in the raw folder of each administrator knowledge base, in library then path order.

    A missing or malformed ``doc_meta.json`` only means no bibliographic record: titles then come from file names.
    """
    from pathlib import Path

    from deeptutor.services.rag.book_meta_index import BookMetaIndex

    books: list[dict[str, Any]] = []
    for kb_name in manager.list_knowledge_bases():
        try:
            kb_dir = Path(manager.get_knowledge_base_path(kb_name))
        except Exception:  # noqa: BLE001 - a broken library entry must not hide the others
            continue
        raw = kb_dir / "raw"
        if not raw.is_dir():
            continue
        index = BookMetaIndex(kb_dir.parent)
        for path in sorted(raw.rglob("*"), key=lambda p: str(p).lower()):
            if path.is_file() and not path.name.startswith(".") and path.suffix.lower() in BOOK_SUFFIXES:
                key = path.relative_to(raw).as_posix()
                try:
                    bib = index.get(kb_dir.name, key)
                except Exception:  # noqa: BLE001 - a bad record must not hide the book
                    bib = None
                books.append(_book_entry(kb_name, key, bib))
    return books


def _source_out(
    row: dict[str, Any], spans: list[dict[str, Any]], index: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One source as the admin sees it, with its chapter page spans (from ``chapter_spans_detail``) and the
    read-only status of its exercise index (``None`` until a build has run)."""
    out = dict(row)
    for key in ("enabled", "exercises_include_answers"):
        out[key] = bool(out[key])
    out["effective_attribution"] = effective_attribution(out["name"], out["attribution"], out["edition"])
    out["answer_page_index_ranges"] = page_ranges_of(out)
    out["answer_page_origin"] = out.get("answer_page_origin") or "manual"
    out["answer_page_confidence"] = out.get("answer_page_confidence")
    out["printed_page_one_index"] = out.get("printed_page_one_index")
    out["chapter_page_ranges"] = [
        {key: span[key] for key in ("chapter_key", "page_index_start", "page_index_end", "origin", "confidence")}
        for span in spans
        if span["source_id"] == out["source_id"]
    ]
    out.pop("answer_page_index_ranges_json", None)
    summary = (index or {}).get("summary") or {}
    out["exercise_index"] = (
        None
        if index is None
        else {
            "status": index.get("status"),
            "chapters": int(summary.get("chapters") or 0),
            "problems": int(summary.get("problems") or 0),
            "answers_matched": int(summary.get("answers_matched") or 0),
            "needs_review": list(index.get("needs_review_titles") or []),
            "error": index.get("error") or "",
            "updated_at": index.get("updated_at"),
        }
    )
    return out


def _source_out_one(store: QuestionBankStore, source_id: str) -> dict[str, Any]:
    return _source_out(
        _existing(store, source_id),
        store.chapter_spans_detail([source_id]),
        store.exercise_index_header(source_id),
    )


def _chapter_span_payload(
    ranges: list[ChapterPageRange] | None,
) -> tuple[dict[str, tuple[int, int]], dict[str, str], dict[str, float | None]]:
    """Validate and split chapter page ranges into the store's ``spans`` / ``origins`` / ``confidences``.

    A chapter repeated in the list and two chapters covering the same page are both refused: the administrator
    form reports the clash on the row, and a stored book must not have two page spans for one page.

    Answer ranges are deliberately different: ``normalize_page_ranges`` merges overlapping or adjacent pairs
    into one, because they describe one answer section and the retrieval exclusion only needs the union. The
    form still refuses an overlap inline, so the administrator sees the clash before anything is merged; the
    merge is what a non-API writer (an importer) gets. Chapter spans are never merged: two chapters sharing a
    page means the table of contents was read wrong, and silently joining them would hide it.
    """
    spans: dict[str, tuple[int, int]] = {}
    origins: dict[str, str] = {}
    confidences: dict[str, float | None] = {}
    for item in ranges or []:
        if item.chapter_key in spans:
            raise _error(422, "duplicate_chapter_pages", f"Chapter listed twice: {item.chapter_key}")
        spans[item.chapter_key] = (item.page_index_start, item.page_index_end)
        origins[item.chapter_key] = item.origin
        confidences[item.chapter_key] = item.confidence
    ordered = sorted(spans.items(), key=lambda pair: pair[1][0])
    previous_key, previous_end = "", -1
    for key, (start, end) in ordered:
        if start <= previous_end:
            raise _error(422, "overlapping_chapter_pages", f"Chapters {previous_key} and {key} share pages")
        previous_key, previous_end = key, end
    return spans, origins, confidences


def _item_out(row: dict[str, Any]) -> dict[str, Any]:
    """An item row as the admin sees it: no solution fields, anchors kept."""
    return {
        "item_id": row["item_id"],
        "source_id": row["source_id"],
        "number_label": row["number_label"],
        "chapter_key": row["chapter_key"],
        "chapter_label": row["chapter_label"],
        "section": row["section"],
        "ordinal": row["ordinal"],
        "stem": row["stem"],
        "stem_translated": row["stem_translated"],
        "options": json.loads(row["options_json"] or "[]"),
        "qtype": row["qtype"],
        "is_proof": bool(row["is_proof"]),
        "verifiability": row["verifiability"],
        "difficulty": row["difficulty"],
        "answer_status": row["answer_status"],
        "kind": row["kind"],
        "status": row["status"],
        "page": row["page"],
        "gradable": bool(row["gradable"]),
    }


def _answer_book(
    kind: str,
    question: tuple[str | None, str | None],
    answer: tuple[str | None, str | None],
) -> tuple[str | None, str | None]:
    """The answer book to store: both parts or neither, never the question book, and none for a kind without books."""
    kb, doc = (answer[0] or None), (answer[1] or None)
    if (kb is None) != (doc is None):
        raise _error(
            422, "incomplete_answer_book", "solution_kb_name and solution_document_key must be set together"
        )
    if kind not in BOOK_KINDS:
        return None, None
    if kb is not None and (kb, doc) == ((question[0] or None), (question[1] or None)):
        raise _error(422, "answer_book_is_question_book", "The answer book must differ from the question book")
    return kb, doc


def _validate_choices(kind: str | None, display_mode: str | None) -> None:
    if kind is not None and kind not in SOURCE_KINDS:
        raise _error(422, "invalid_kind", f"kind must be one of {', '.join(SOURCE_KINDS)}")
    if display_mode is not None and display_mode not in DISPLAY_MODES:
        raise _error(422, "invalid_display_mode", f"display_mode must be one of {', '.join(DISPLAY_MODES)}")


def _existing(store: QuestionBankStore, source_id: str) -> dict[str, Any]:
    source = store.get_source(source_id)
    if source is None:
        raise _error(404, "source_not_found", f"Unknown source: {source_id}")
    return source


@router.get("/sources")
async def list_sources() -> dict[str, Any]:
    store = _store()
    rows = store.list_sources()
    ids = [row["source_id"] for row in rows]
    spans = store.chapter_spans_detail(ids)
    indexes = store.exercise_index_headers(ids)
    return {"sources": [_source_out(row, spans, indexes.get(row["source_id"])) for row in rows]}


@router.post("/sources", status_code=201)
async def create_source(body: SourceCreate) -> dict[str, Any]:
    store = _store()
    _validate_choices(body.kind, body.display_mode)
    source_id = body.source_id or f"src-{uuid.uuid4().hex[:12]}"
    if not _SOURCE_ID.match(source_id):
        raise _error(422, "invalid_source_id", "source_id must be 1-64 letters, digits, '.', '_' or '-'")
    solution_kb, solution_doc = _answer_book(
        body.kind, (body.kb_name, body.document_key), (body.solution_kb_name, body.solution_document_key)
    )
    # Validate the chapter page spans before writing anything, so a bad span cannot leave a half-made source.
    chapter_payload = (
        _chapter_span_payload(body.chapter_page_ranges)
        if body.chapter_page_ranges is not None and body.kind in BOOK_KINDS
        else None
    )
    _answer_pages_given(body.exercises_include_answers, body.answer_page_index_ranges)
    page_count = _book_page_count(body.kb_name, body.document_key)
    _within_book(page_count, [i for pair in body.answer_page_index_ranges for i in pair], "Answer pages")
    if body.printed_page_one_index is not None:
        _within_book(page_count, [body.printed_page_one_index], "Printed page 1")
    if chapter_payload is not None:
        _within_book(
            page_count,
            [i for pair in chapter_payload[0].values() for i in pair],
            "Chapter pages",
        )
    created = store.create_source(
        source_id,
        name=body.name,
        kind=body.kind,
        subject=body.subject,
        kb_name=body.kb_name or None,
        document_key=body.document_key or None,
        solution_kb_name=solution_kb,
        solution_document_key=solution_doc,
        answer_page_index_ranges=body.answer_page_index_ranges,
        answer_page_origin=body.answer_page_origin,
        answer_page_confidence=_answer_confidence(body.answer_page_origin, body.answer_page_confidence),
        printed_page_one_index=body.printed_page_one_index,
        edition=body.edition,
        url=body.url,
        license=body.license,
        license_url=body.license_url,
        attribution=body.attribution,
        exercises_include_answers=body.exercises_include_answers,
        display_mode=body.display_mode,
        enabled=False,
        **(
            {}
            if chapter_payload is None
            else {
                "chapter_spans": chapter_payload[0],
                "chapter_origins": chapter_payload[1],
                "chapter_confidences": chapter_payload[2],
            }
        ),
    )
    if not created:
        raise _error(409, "source_exists", f"Source already exists: {source_id}")
    # Extract the book's exercises in the background; the list shows the result when it is done.
    ExerciseIndexJobs.process().schedule(source_id)
    return {"source": _source_out_one(store, source_id)}


@router.put("/sources/{source_id}")
async def update_source(source_id: str, body: SourceUpdate) -> dict[str, Any]:
    store = _store()
    current = _existing(store, source_id)
    _validate_choices(body.kind, body.display_mode)
    sent = body.model_fields_set
    if "kind" in sent and body.kind is None:
        raise _error(422, "invalid_kind", f"kind must be one of {', '.join(SOURCE_KINDS)}")
    merged = {**current, **{k: getattr(body, k) for k in sent if k in current}}
    # There is no importer for open-bank kinds any more. Rows it left behind stay readable, but no write
    # may carry their kind back through the store (which validates against SOURCE_KINDS): answer with a clear
    # 409 instead of an unhandled ValueError. Sending a valid kind is the way to re-register such a row.
    if merged["kind"] not in SOURCE_KINDS:
        raise _error(
            409,
            "source_kind_unsupported",
            f"Source kind {merged['kind']!r} is no longer supported; register this source again as a book source.",
        )
    answer_keys = ("solution_kb_name", "solution_document_key")
    if sent & {"kind", "kb_name", "document_key", *answer_keys}:
        answer = tuple(
            getattr(body, k) if k in sent else current.get(k) for k in answer_keys
        )
        solution_kb, solution_doc = _answer_book(
            merged["kind"], (merged["kb_name"], merged["document_key"]), answer
        )
        if (solution_kb, solution_doc) != (current.get(answer_keys[0]), current.get(answer_keys[1])):
            sent = sent | set(answer_keys)
            body = body.model_copy(update={answer_keys[0]: solution_kb or "", answer_keys[1]: solution_doc or ""})
    # The answer pages, chapter spans and page offset describe one book: a source moved to another book loses them
    # unless the same request gives new page ranges (chapter spans come back with the next import).
    book_changed = any(
        k in sent and (getattr(body, k) or None) != (current.get(k) or None) for k in ("kb_name", "document_key")
    )
    if book_changed:
        if "answer_page_index_ranges" not in sent:
            sent = sent | {"answer_page_index_ranges"}
            body = body.model_copy(update={"answer_page_index_ranges": []})
        cleared: dict[str, Any] = {}
        if "printed_page_one_index" not in sent:
            cleared["printed_page_one_index"] = None
        if "answer_page_origin" not in sent:
            cleared["answer_page_origin"] = "manual"
        if "answer_page_confidence" not in sent:
            cleared["answer_page_confidence"] = None
        if cleared:
            sent = sent | set(cleared)
            body = body.model_copy(update=cleared)
    # Everything is validated before the first write: a refused request must leave the source, its pages and its
    # chapter spans exactly as they were.
    chapter_payload = (
        _chapter_span_payload(body.chapter_page_ranges)
        if "chapter_page_ranges" in sent and body.chapter_page_ranges is not None
        else None
    )
    if book_changed and chapter_payload is None:
        chapter_payload = ({}, {}, {})
    if sent & {"exercises_include_answers", "answer_page_index_ranges"}:
        _answer_pages_given(
            bool(body.exercises_include_answers if "exercises_include_answers" in sent else current.get("exercises_include_answers")),
            body.answer_page_index_ranges if "answer_page_index_ranges" in sent else page_ranges_of(current),
        )
    page_count = _book_page_count(merged.get("kb_name"), merged.get("document_key"))
    if "answer_page_index_ranges" in sent:
        _within_book(
            page_count,
            [i for pair in (body.answer_page_index_ranges or []) for i in pair],
            "Answer pages",
        )
    if body.printed_page_one_index is not None:
        _within_book(page_count, [body.printed_page_one_index], "Printed page 1")
    if chapter_payload is not None:
        _within_book(page_count, [i for pair in chapter_payload[0].values() for i in pair], "Chapter pages")
    fields: dict[str, Any] = {}
    mapping = {"license": "license_name"}
    for key in sent:
        if key == "chapter_page_ranges":
            continue
        value = getattr(body, key)
        if key == "answer_page_origin" and value is None:
            # A cleared origin is the administrator's own range, never a detected one.
            value = "manual"
        if key in _NULLABLE_BINDINGS:
            value = value or None
        elif value is None and key not in ("answer_page_confidence", "printed_page_one_index"):
            # The two page-range numbers may be cleared with an explicit null; every other field keeps its value.
            continue
        fields[mapping.get(key, key)] = value
    if "answer_page_origin" in fields or "answer_page_confidence" in fields:
        # The pair travels together: a manual range never keeps a detection's confidence.
        fields["answer_page_confidence"] = _answer_confidence(
            fields.get("answer_page_origin", current.get("answer_page_origin")),
            fields.get("answer_page_confidence", current.get("answer_page_confidence")),
        )
    if chapter_payload is not None:
        fields["chapter_spans"] = chapter_payload[0]
        fields["chapter_origins"] = chapter_payload[1]
        fields["chapter_confidences"] = chapter_payload[2]
    store.add_source(
        source_id,
        name=fields.pop("name", current["name"]),
        kind=fields.pop("kind", current["kind"]),
        **fields,
    )
    # A changed book or answer place makes the cached exercises stale; an unchanged one is a no-op build.
    ExerciseIndexJobs.process().schedule(source_id)
    return {"source": _source_out_one(store, source_id)}


@router.post("/sources/{source_id}/enabled")
async def set_source_enabled(source_id: str, body: EnabledBody) -> dict[str, Any]:
    store = _store()
    _existing(store, source_id)
    # The switch only changes ``enabled``. It deliberately bypasses the kind vocabulary: a row left by the
    # removed importer can still be switched off, even though readers already skip its unknown kind.
    store.set_source_enabled(source_id, body.enabled)
    return {"source": _source_out_one(store, source_id)}


@router.get("/books")
def list_books() -> dict[str, Any]:
    """The books a source can be bound to (question book or answer book), with a suggested title and edition.

    Without the knowledge module installed there are no books to offer, so the list is empty rather than an error.
    """
    try:
        return {"books": library_books(_kb_manager())}
    except ImportError:
        return {"books": []}


@router.get("/sources/{source_id}/stats")
async def source_stats(source_id: str) -> dict[str, Any]:
    store = _store()
    _existing(store, source_id)
    return store.source_stats(source_id)


@router.get("/sources/{source_id}/items")
async def list_items(
    source_id: str,
    chapter_key: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    store = _store()
    _existing(store, source_id)
    rows, total = store.list_items_admin(source_id, chapter_key=chapter_key, limit=limit, offset=offset)
    return {"items": [_item_out(row) for row in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/items/{item_id}")
async def get_item(item_id: str) -> dict[str, Any]:
    """One item with its solutions: the administrator's preview, and the only route that returns a solution."""
    row = _store().get_item_admin(item_id)
    if row is None:
        raise _error(404, "item_not_found", f"Unknown item: {item_id}")
    return {"item": {**_item_out(row), "kp_labels": row["kp_labels"]}, "solutions": row["solutions"]}
