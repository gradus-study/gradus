# MIT-licensed project file (not derived from DeepTutor sources).
"""Search the libraries a student owns beside the textbook library."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
import contextvars
from dataclasses import dataclass, field
import logging
from pathlib import Path
from typing import Any

from deeptutor.services.rag.index_probe import (
    latest_published_fulltext_index_version,
    latest_ready_provider_version,
)
from deeptutor.services.rag.pipelines.library_search.chunk_types import ChunkIdentity
from deeptutor.services.rag.pipelines.library_search.coverage import indexed_and_unread_documents
from deeptutor.services.rag.pipelines.library_search.final_sources import content_hash
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

from .other_language import other_language_test, with_other_language
from .ranking import reciprocal_rank_fusion

logger = logging.getLogger(__name__)

#: This many passages of all own libraries together are matched by words and at most returned.
#: They have rerank requests of their own, so they never take a place from the textbook or fail
#: with it.
OWN_POOL = 20
#: The first passages of a library in another language than the question's that may be ranked.
_MAX_READ = 3000
_PER_QUERY = 100
#: Only this many libraries are searched, those with the newest index first.
MAX_OWN_LIBRARIES = 5
#: After the textbook is ranked, the own materials get at most this much more time.
WAIT_SECONDS = 3.0
#: A part of ``WAIT_SECONDS``: the last reads, after the ranking.
_SOURCES_SECONDS = 0.5
#: Opening the libraries, and finding passages in them, take at most this long each.
_STEP_SECONDS = 2.0
#: An abandoned read keeps its thread until it ends. Reads of own libraries have threads of their
#: own, so that slow ones cannot take those the textbook search needs.
_threads = ThreadPoolExecutor(max_workers=16, thread_name_prefix="own-library")


def run_apart(call: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
    """``asyncio.to_thread`` on the threads for own libraries."""
    context = contextvars.copy_context()
    return asyncio.get_running_loop().run_in_executor(_threads, context.run, call, *args)


@dataclass(frozen=True)
class _OpenLibrary:
    ref: str
    raw: Path
    directory: Path
    #: The files that exist and are in the index. A deleted file may still be in the index.
    documents: list[str]
    indexed_at: float


@dataclass
class OwnSearchResult:
    """``sources`` are best first and carry their ``library_ref``.

    One text may occur in several files; the caller keeps one of them.
    """

    sources: list[dict[str, Any]] = field(default_factory=list)
    #: Files that could be searched if they were in the index.
    unread_files: int = 0
    unsupported_files: int = 0
    #: Libraries with searchable files that were left out by ``MAX_OWN_LIBRARIES``.
    over_limit: int = 0
    #: ``search_timeout`` or ``search_failed`` if a library or the ranking failed.
    failure: str | None = None
    held: bool = False
    #: Passages in another language than the question that were neither ranked nor searched with
    #: words of their language.
    unranked: int = 0


def _open(ref: str, kb_dir: Path) -> tuple[_OpenLibrary | None, tuple[int, int]]:
    """The library if it can be searched, and its numbers of unread and of unsupported files."""
    version = latest_ready_provider_version(
        kb_dir, "library_search"
    ) or latest_published_fulltext_index_version(kb_dir)
    directory = Path(str(version["storage_path"])) if version else None
    documents, unread, unsupported = indexed_and_unread_documents(kb_dir, directory)
    if directory is None or not documents:
        return None, (unread, unsupported)
    indexed_at = storage.database_path(directory).stat().st_mtime
    library = _OpenLibrary(ref, kb_dir / "raw", directory, documents, indexed_at)
    return library, (unread, unsupported)


async def _finished(calls: Sequence[tuple[Any, ...]], timeout: float) -> list[Any]:
    """Run blocking calls side by side; a failed or unfinished one is an exception in its place."""
    if not calls:
        return []
    tasks = [run_apart(*call) for call in calls]
    try:
        done, _ = await asyncio.wait(tasks, timeout=timeout)
    finally:
        for task in tasks:
            task.cancel()
    return [
        TimeoutError() if task not in done else task.exception() or task.result() for task in tasks
    ]


class OwnLibraries:
    """The own libraries of one request, opened before the search starts."""

    def __init__(
        self,
        opened: list[_OpenLibrary],
        left_out: list[tuple[int, int]],
        over_limit: int,
        failure: str | None,
    ) -> None:
        self._opened = opened
        self._unread = sum(unread for unread, _ in left_out)
        self._unsupported = sum(unsupported for _, unsupported in left_out)
        self._over_limit = over_limit
        self._failure = failure

    @classmethod
    async def open(cls, folders: Mapping[str, Path]) -> OwnLibraries:
        """``folders`` maps each library's reference to its folder. One bad library is left out."""
        opened, left_out, failure = [], [], None
        for item in await _finished(
            [(_open, ref, folder) for ref, folder in folders.items()], _STEP_SECONDS
        ):
            if isinstance(item, Exception):
                logger.warning("own_library_unreadable type=%s", type(item).__name__)
                failure = _reason(item)
            elif item[0] is None:
                left_out.append(item[1])
            else:
                opened.append(item)
        # Libraries without a searchable file take no place among those that are searched.
        opened.sort(key=lambda item: item[0].indexed_at, reverse=True)
        used = opened[:MAX_OWN_LIBRARIES]
        return cls(
            [library for library, _ in used],
            left_out + [files for _, files in used],
            len(opened) - len(used),
            failure,
        )

    @property
    def directories(self) -> list[Path]:
        return [library.directory for library in self._opened]

    async def search(
        self,
        pipeline: Any,
        query: str,
        queries: Sequence[str],
        *,
        is_held: Callable[[dict[str, Any]], bool],
        translated: bool,
        timeout: float,
        textbook: asyncio.Future[Any] | None = None,
    ) -> OwnSearchResult:
        """Find passages with the queries written for the textbook and score them.

        Passages in another language than ``query`` are scored without being found first. Beside
        a textbook that is done only if no query has words of their language (``translated``).

        Failures are reported in the result. ``textbook`` is the ranking of the textbook that runs
        meanwhile: after it, this search takes at most ``WAIT_SECONDS`` more.
        """
        from .search import rank_passages

        result = OwnSearchResult(
            unread_files=self._unread,
            unsupported_files=self._unsupported,
            over_limit=self._over_limit,
            failure=self._failure,
        )
        if not self._opened:
            return result
        deadline = asyncio.get_running_loop().time() + timeout

        async def limit() -> None:
            if textbook is None:
                await asyncio.sleep(timeout)
            else:
                await asyncio.wait({textbook})
                await asyncio.sleep(WAIT_SECONDS - _SOURCES_SECONDS)

        stop = asyncio.create_task(limit())
        try:
            seconds = min(_STEP_SECONDS, timeout)
            direct = textbook is None or not translated
            groups, (others, unranked) = await asyncio.gather(
                self._recall(pipeline, queries, is_held, result, seconds),
                self._other_language(pipeline, query, is_held, result, seconds)
                if direct
                else _nothing(),
            )
            matched = {content_hash(copies[0]["content"]) for copies in groups}
            unmatched = [copies for text, copies in others.items() if text not in matched]
            ranked, left_out = with_other_language(groups, unmatched)
            if not translated:
                result.unranked = unranked + left_out
            if not ranked:
                return result
            # Without a rerank answer a passage has no match score; its word score is none.
            rows = [
                dict(
                    copies[0],
                    text=copies[0]["content"],
                    score=None,
                    _copies=copies,
                    _matched=index < len(groups),
                )
                for index, copies in enumerate(ranked)
            ]
            left = max(0.0, deadline - asyncio.get_running_loop().time())
            rows, failures = await rank_passages(query, rows, timeout=left, stop=stop)
            if failures:
                result.failure = _reason(failures[0])
            # Without a score nothing speaks for a passage that no word matched.
            rows = [row for row in rows if row["score"] is not None or row["_matched"]][:OWN_POOL]
        finally:
            stop.cancel()
        (sources,) = await _finished([(self._sources, pipeline, rows)], _SOURCES_SECONDS)
        if isinstance(sources, Exception):
            result.failure = _reason(sources)
        else:
            result.sources = sources
        return result

    async def _recall(
        self,
        pipeline: Any,
        queries: Sequence[str],
        is_held: Callable[[dict[str, Any]], bool],
        result: OwnSearchResult,
        timeout: float,
    ) -> list[list[dict[str, Any]]]:
        """The best passages, each with its copies in other files. A slow library is left out."""
        texts = list(dict.fromkeys(queries))

        def read(library: _OpenLibrary) -> list[list[dict[str, Any]]]:
            return [
                [
                    _labelled(library, row)
                    for row in pipeline._fts_queries(
                        library.directory,
                        queries=[text],
                        per_query_limit=_PER_QUERY,
                        document_keys=library.documents,
                    )
                ]
                for text in texts
            ]

        rankings = []
        for found in await _finished([(read, library) for library in self._opened], timeout):
            if isinstance(found, Exception):
                logger.warning("own_library_search_failed type=%s", type(found).__name__)
                result.failure = _reason(found)
                continue
            for rows in found:
                kept = [row for row in rows if not is_held(row)]
                result.held = result.held or len(kept) < len(rows)
                rankings.append(kept)
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in reciprocal_rank_fusion(rankings, limit=_PER_QUERY):
            groups.setdefault(content_hash(row["content"]), []).append(row)
        return list(groups.values())[:OWN_POOL]

    async def _other_language(
        self,
        pipeline: Any,
        question: str,
        is_held: Callable[[dict[str, Any]], bool],
        result: OwnSearchResult,
        timeout: float,
    ) -> tuple[dict[str, list[dict[str, Any]]], int]:
        """Passages not in the question's language, by text, and how many more there are."""
        is_other = other_language_test(question)

        def read(library: _OpenLibrary) -> tuple[list[dict[str, Any]], int]:
            rows, more = storage.read_passages(
                storage.database_path(library.directory),
                library.documents,
                wanted=is_other,
                limit=_MAX_READ,
            )
            return [_labelled(library, pipeline._as_candidate(row, "")) for row in rows], more

        groups: dict[str, list[dict[str, Any]]] = {}
        unread = 0
        for found in await _finished([(read, library) for library in self._opened], timeout):
            if isinstance(found, Exception):
                logger.warning("own_library_read_failed type=%s", type(found).__name__)
                result.failure = _reason(found)
                continue
            rows, more = found
            unread += more
            for row in rows:
                if is_held(row):
                    result.held = True
                else:
                    groups.setdefault(content_hash(row["content"]), []).append(row)
        return groups, unread

    def _sources(self, pipeline: Any, ranked: list[dict[str, Any]]) -> list[dict[str, Any]]:
        sources = []
        for passage in ranked:
            for row in passage["_copies"]:
                library = row["_library"]
                # The file may have been deleted since the search began.
                if not (library.raw / str(row["document_key"])).is_file():
                    continue
                candidate = dict(row["_row"], score=passage["score"])
                pipeline._attach_section_headers(library.directory, [candidate])
                sources.append(pipeline._source(candidate) | {"library_ref": library.ref})
        return sources


async def _nothing() -> tuple[dict[str, list[dict[str, Any]]], int]:
    return {}, 0


def _labelled(library: _OpenLibrary, row: dict[str, Any]) -> dict[str, Any]:
    # The row's own id is a number that every index starts again.
    return dict(row, _library=library, _row=row, chunk_id=ChunkIdentity.of(row)[0])


def _reason(error: Exception) -> str:
    return "search_timeout" if isinstance(error, TimeoutError) else "search_failed"
