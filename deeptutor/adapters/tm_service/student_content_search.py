# MIT-licensed project file (not derived from DeepTutor sources).
"""Search in what the student has: first what they sent in this conversation, then the rest."""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
import logging
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any

from .contracts import RetrievalSourceItem
from .given_passages import UNREAD_NOTE, read_given_texts
from .own_materials import OwnMaterials, drop_copies, measure_own_rows
from .retrieval_search_v5_runtime import (
    classify_kb_search,
    classify_search_failure,
    course_books,
    describe_own_rows,
    look_up_own_materials,
    mark_course_files,
    match_score,
    match_threshold,
    safe_notes,
    search_own_alone,
    source_item,
    textbook_folder,
)

if TYPE_CHECKING:
    from deeptutor.services.rag import AttachmentSearchState

    from .retrieval_grant import RetrievalGrant
    from .retrieval_search_v5_contract import RetrievalSearchV5Request, RetrievalSearchV5Response
    from .retrieval_service import TmRetrievalService

logger = logging.getLogger(__name__)

#: The dialogue planner of the tutor service waits 30 seconds for a whole search.
RANKING_SECONDS = 10.0
#: Both steps together. The tutor's 30 seconds also hold the way there and back.
TOTAL_SECONDS = 25.0
#: The part of the time left that the sent files may take; the own libraries need the rest.
FIRST_STEP_SHARE = 0.6


async def search_what_the_student_has(
    service: TmRetrievalService,
    request_body: RetrievalSearchV5Request,
    grant: RetrievalGrant,
    top_k: int,
) -> RetrievalSearchV5Response:
    """Passages of what the student sent; without a match there, also of their own libraries.

    A student who says "my notes" does not say whether they sent them now or saved them earlier.
    Shared books and the web are never asked, however weak the answer is.
    """
    from deeptutor.services.rag import is_attachment_passage

    deadline = time.monotonic() + TOTAL_SECONDS
    excluded = request_body.exclude_chunk_ids or []
    libraries = None
    folders: list[Path] = []
    if any(not is_attachment_passage(value) for value in excluded):
        # What a library gave earlier may also be in a file the student sent.
        libraries = await _find_libraries(service, request_body, grant)
        folders = [*libraries.own.folders.values()]
        if libraries.textbook is not None:
            folders.append(textbook_folder(libraries.textbook))
    given = await read_given_texts(grant.turn_id, excluded, folders)
    sent = await search_student_content(
        grant.turn_id,
        request_body.query,
        top_k=top_k,
        exclude_chunk_ids=excluded,
        exclude_hashes=given.hashes,
        seconds=(deadline - time.monotonic()) * FIRST_STEP_SHARE,
    )
    notes = [UNREAD_NOTE] if given.unread else []
    if sent.outcome == "results":
        return sent.model_copy(update={"notes": safe_notes([*sent.notes, *notes])})
    if libraries is None:
        libraries = await _find_libraries(service, request_body, grant)
    own = libraries.own
    result = None
    books: asyncio.Task[Any] | None = None
    if own.libraries:
        books = asyncio.create_task(course_books(service, grant.turn_id))
        try:
            alone = await search_own_alone(
                service, request_body, own, deadline, held_hashes=given.hashes
            )
            result = alone.pop("own", None)
        except BaseException:
            books.cancel()
            raise
    own.report(result, match_threshold())
    rows = describe_own_rows(service, own, result, notes)
    if books is not None:
        try:
            async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                used = await books
            if rows and libraries.unresolved:
                raise LookupError("The textbook library is not known")
            textbook = getattr(libraries.textbook, "name", None)
            mark_course_files(rows, used, own.course_names(textbook))
        except Exception:
            notes.append("Optional course preference lookup failed.")
    held = result is not None and result.held
    notes += own.notes
    return _joined(request_body.query, sent, own, rows, notes, top_k=top_k, held=held)


@dataclass(frozen=True, slots=True)
class _Libraries:
    own: OwnMaterials
    #: The shared textbook library of the turn; ``unresolved`` if it could not be looked up.
    textbook: Any = None
    unresolved: bool = False


async def _find_libraries(
    service: TmRetrievalService, request_body: RetrievalSearchV5Request, grant: RetrievalGrant
) -> _Libraries:
    """The student's own libraries, and the textbook library, which is never searched here."""
    from deeptutor.services.rag.hybrid.own_libraries import WAIT_SECONDS

    async def textbook() -> tuple[Any, bool]:
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                _route, resource = await asyncio.to_thread(
                    service._resolve_route, request_body, grant
                )
            return resource, False
        except Exception as exc:
            logger.warning("textbook_unresolved type=%s", type(exc).__name__)
            return None, True

    own, (resource, unresolved) = await asyncio.gather(
        look_up_own_materials(service, WAIT_SECONDS), textbook()
    )
    return _Libraries(own, resource, unresolved)


def _joined(
    query: str,
    sent: RetrievalSearchV5Response,
    own: OwnMaterials,
    own_rows: Sequence[dict[str, Any]],
    notes: Sequence[str],
    *,
    top_k: int,
    held: bool,
) -> RetrievalSearchV5Response:
    """One answer: the passages the student sent go first, and leave the others half the places."""
    sent_rows = [source.model_dump() for source in sent.sources]
    _, rows = drop_copies(sent_rows, measure_own_rows(sent_rows, own_rows))
    room = min(len(rows), max((top_k + 1) // 2, top_k - len(sent.sources)))
    sources = [*sent.sources[: top_k - room], *map(source_item, rows[:room])]
    if not rows:
        # What failed may answer another search, so not all has been given.
        reason = sent.reason_code
        if reason in ("no_sources", "no_more_sources"):
            held = held or reason == "no_more_sources"
            reason = "no_more_sources" if held and not own.incomplete else "no_sources"
        return sent.model_copy(
            update={"reason_code": reason, "notes": safe_notes([*sent.notes, *notes])}
        )
    answer = classify_kb_search(
        result={"retrieval": {"qgate": {"status": "failed"}}},
        sources=sources,
        threshold=match_threshold(),
    )
    if sent.outcome == "unavailable":
        notes = [f"部分检索不可用:{sent.reason_code}", *notes]
    return answer.model_copy(
        update={
            "notes": safe_notes([*sent.notes, *notes, *answer.notes]),
            "query": query,
            "requested_top_k": top_k,
            "returned_count": len(sources),
            "figures": [],
            "figure_candidates_count": 0,
            "scope_applied": False,
        }
    )


async def search_student_content(
    turn_id: str,
    query: str,
    *,
    top_k: int,
    exclude_chunk_ids: Sequence[str] = (),
    exclude_hashes: Collection[str] = (),
    seconds: float = TOTAL_SECONDS,
) -> RetrievalSearchV5Response:
    """Passages of the long files that the student sent on the branch of this turn, best first.

    Files of deleted messages and of other versions of a message are neither searched nor counted.
    The question's own words find the passages in its language; those in another language are all
    candidates, up to a limit (``other_language``). A reranker measures them, so no query is written, no figure is
    selected and no other source is asked, whatever the result. Short files are not searched: the
    tutor service reads them whole. A search that could not run is ``unavailable``; notes name
    files that could not be searched. ``exclude_hashes``: the texts of ``exclude_chunk_ids``.
    """
    deadline = time.monotonic() + seconds
    from deeptutor.services.rag import student_files_state
    from deeptutor.services.session.ports import session_reader

    try:
        async with asyncio.timeout(seconds):
            listed = await session_reader().list_turn_attachments(turn_id)
            if listed is None:
                raise LookupError("The turn has no saved student message")
            session_id = listed[0]["session_id"] if listed else ""
            files = await asyncio.to_thread(
                _still_there, session_id, [item["attachment_id"] for item in listed]
            )
            state = await asyncio.to_thread(student_files_state, session_id, files)
            excluded = frozenset(exclude_chunk_ids)
            rows, unread, failures = (
                await _find(session_id, files, query, excluded, exclude_hashes, deadline)
                if state.passages
                else ([], 0, [])
            )
            held = bool(
                excluded
                and state.passages
                and not rows
                and not unread
                and (await _candidates(session_id, files, query))[0]
            )
    except Exception as exc:
        logger.warning("Student content search failed: %s", type(exc).__name__)
        return classify_search_failure(phase="search", error=exc)
    sources = [
        RetrievalSourceItem.model_validate(
            {**row, "source_identity": "from_student", "material_role": "none"}
        )
        for row in rows[:top_k]
    ]
    threshold = match_threshold()
    response = classify_kb_search(
        result={"retrieval": {"qgate": {"status": "failed"}}},
        sources=sources,
        threshold=threshold,
        held=held,
    )
    matching = sum((match_score(row.get("score")) or 0.0) >= threshold for row in rows[top_k:])
    notes = [
        *(_notes(state, found=bool(rows) or held) if files else []),
        *([f"Student files left out: {matching} matching passages."] if matching else []),
        *(
            [f"Student files in another language searched by shared words only: {unread} passages."]
            if unread and response.outcome == "weak"
            else []
        ),
        # The tutor service writes the same sentence when one of its own searches fails.
        *(f"部分检索不可用:{reason}" for reason in failures),
    ]
    return response.model_copy(
        update={
            "notes": safe_notes([*notes, *response.notes]),
            "query": query,
            "requested_top_k": top_k,
            "returned_count": len(sources),
            "figures": [],
            "figure_candidates_count": 0,
            "scope_applied": False,
        }
    )


async def _find(
    session_id: str,
    files: frozenset[str],
    query: str,
    excluded: frozenset[str],
    hashes: Collection[str],
    deadline: float,
) -> tuple[list[Mapping[str, Any]], int, list[str]]:
    """Ranked passages, how many in another language were left out, and why a part is unranked."""
    from deeptutor.services.rag.hybrid.search import rank_passages

    rows, unread = await _candidates(session_id, files, query, excluded, hashes)
    # Ranking ends before the step does, so that what was found is returned unscored.
    left = max(0.0, deadline - time.monotonic() - 0.2)
    rows, failures = await rank_passages(query, rows, timeout=min(RANKING_SECONDS, left))
    reasons = {
        "search_timeout" if isinstance(exc, TimeoutError) else "search_failed" for exc in failures
    }
    return rows, unread, sorted(reasons)


def _still_there(session_id: str, files: Sequence[str]) -> frozenset[str]:
    """Without the long PDFs whose copy the student deleted from their library."""
    from deeptutor.knowledge.metadata import MetadataReadError
    from deeptutor.services.rag import library_copy_state

    present = set()
    for name in files:
        try:
            state = library_copy_state(session_id, name)
        except MetadataReadError:
            logger.warning(
                "Could not check whether a student file remains in its library; keeping it eligible",
                exc_info=True,
            )
            state = "kept"
        if state != "deleted":
            present.add(name)
    return frozenset(present)


async def _candidates(
    session_id: str,
    files: frozenset[str],
    query: str,
    excluded: frozenset[str] = frozenset(),
    hashes: Collection[str] = (),
) -> tuple[list[Mapping[str, Any]], int]:
    from deeptutor.services.rag import other_language_passages, search_attachment_chunks
    from deeptutor.services.rag.hybrid.other_language import with_other_language
    from deeptutor.services.rag.hybrid.search import RERANK_POOL

    rows = await asyncio.to_thread(
        search_attachment_chunks,
        session_id,
        query,
        top_k=RERANK_POOL,
        attachment_ids=files,
        exclude_chunk_ids=excluded,
        exclude_hashes=hashes,
    )
    others = await asyncio.to_thread(
        other_language_passages,
        session_id,
        query,
        attachment_ids=files,
        exclude_chunk_ids=excluded | {row["chunk_id"] for row in rows},
        exclude_hashes=hashes,
    )
    return with_other_language(rows, others)


def _notes(state: AttachmentSearchState, *, found: bool) -> list[str]:
    """Tell "nothing matched" apart from "not looked at".

    The tutor service recognizes these sentences word for word.
    """
    from deeptutor.services.rag import MAX_SEARCHED_PASSAGES

    notes = []
    if not state.passages:
        notes.append("Student files: none in this conversation is long enough to be searched.")
    elif not found:
        notes.append("Student files searched: no matching passage.")
    if state.unfinished:
        notes.append(f"Student files not read yet: {state.unfinished}.")
    if state.unreadable:
        notes.append(f"Student files unreadable: {state.unreadable}.")
    if state.unread_pages:
        notes.append(
            f"Student files with pages that could not be read: {state.unread_pages} pages."
        )
    if state.passages > MAX_SEARCHED_PASSAGES:
        notes.append(
            f"Student files partly searched: {MAX_SEARCHED_PASSAGES} of {state.passages} passages "
            "(newest files first, from their first page)."
        )
    return notes
