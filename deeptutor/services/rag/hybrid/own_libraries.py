# MIT-licensed project file (not derived from DeepTutor sources).
"""Search the libraries a student owns beside the textbook library."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
import contextvars
from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path
from typing import Any

from deeptutor.services.rag.library_search_client import LibrarySearchServiceError
from deeptutor.services.rag.library_search_readers import (
    has_library_identity,
    read_library_statuses,
)
from deeptutor.services.rag.pipelines.library_search.coverage import indexed_and_unread_documents
from deeptutor.services.rag.pipelines.library_search.final_sources import content_hash

from . import other_language
from .other_language import other_language_test

logger = logging.getLogger(__name__)

#: This many passages of all own libraries together are matched by words and at most returned.
#: They have rerank requests of their own, so they never take a place from the textbook or fail
#: with it.
OWN_POOL = 20
# Why: the service scores the wider candidate set before returning at most OWN_POOL groups.
OWN_RERANK_POOL = 50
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


def _open(
    ref: str, kb_dir: Path, status: dict[str, Any]
) -> tuple[_OpenLibrary | None, tuple[int, int]]:
    """The library if it can be searched, and its numbers of unread and of unsupported files."""
    documents, unread, unsupported = indexed_and_unread_documents(kb_dir)
    if not status["usable"] or not documents:
        return None, (unread, unsupported)
    updated = status["last_updated_at"]
    try:
        indexed_at = datetime.fromisoformat(updated.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError, OverflowError):
        indexed_at = 0.0
    library = _OpenLibrary(ref, kb_dir / "raw", kb_dir, documents, indexed_at)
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
        opened, failure = [], None
        identified = {
            ref: folder
            for ref, folder in folders.items()
            if folder.is_dir() and has_library_identity(folder)
        }
        left_out = [(0, 0)] * (len(folders) - len(identified))
        if not identified:
            return cls([], left_out, 0, None)
        try:
            statuses = await asyncio.to_thread(read_library_statuses, identified.values())
        except LibrarySearchServiceError as exc:
            logger.warning("own_library_status_failed type=%s", type(exc).__name__)
            return cls([], [(0, 0)] * len(folders), 0, _reason(exc))
        for item in await _finished(
            [(_open, ref, folder, statuses[folder]) for ref, folder in identified.items()],
            _STEP_SECONDS,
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
        exclude_chunk_ids: Sequence[str] = (),
        exclude_content_hashes: Sequence[str] = (),
    ) -> OwnSearchResult:
        """Find passages with the queries written for the textbook and score them.

        Passages in another language than ``query`` are scored without being found first. Beside
        a textbook that is done only if no query has words of their language (``translated``).

        Failures are reported in the result. ``textbook`` is the ranking of the textbook that runs
        meanwhile: after it, this search takes at most ``WAIT_SECONDS`` more.
        """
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
            others, unranked = (
                await self._other_language(pipeline, query, is_held, result, seconds)
                if direct
                else ({}, 0)
            )
            additional = [row for copies in others.values() for row in copies]
            limit_other = other_language.MAX_RANKED_PASSAGES
            kept_additional = additional[:limit_other]
            unranked += len(additional) - len(kept_additional)
            completed_rows: list[tuple[_OpenLibrary, dict[str, Any]]] = []
            recall = asyncio.create_task(
                self._recall(
                    pipeline,
                    queries,
                    is_held,
                    result,
                    max(0.0, deadline - asyncio.get_running_loop().time()),
                    additional_chunk_ids=[row["chunk_id"] for row in kept_additional],
                    exclude_chunk_ids=exclude_chunk_ids,
                    exclude_content_hashes=exclude_content_hashes,
                    completed_rows=completed_rows,
                )
            )
            done, _ = await asyncio.wait({recall, stop}, return_when="FIRST_COMPLETED")
            if recall not in done:
                recall.cancel()
                await asyncio.gather(recall, return_exceptions=True)
                result.failure = "search_timeout"
                ranked = _group_rows(completed_rows)
            else:
                ranked = recall.result()
            if not translated:
                result.unranked = unranked
            if not ranked:
                return result
        finally:
            stop.cancel()
        (sources,) = await _finished([(self._sources, pipeline, ranked)], _SOURCES_SECONDS)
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
        *,
        additional_chunk_ids: Sequence[str],
        exclude_chunk_ids: Sequence[str],
        exclude_content_hashes: Sequence[str],
        completed_rows: list[tuple[_OpenLibrary, dict[str, Any]]] | None = None,
    ) -> list[dict[str, Any]]:
        """The best passages, each with its copies in other files. A slow library is left out."""
        texts = list(dict.fromkeys(queries))
        from deeptutor.knowledge.document_registry import (
            document_registry,
            ensure_library_label,
        )
        from deeptutor.services.rag.library_search_client import (
            LibrarySearchServiceError,
            project_passage,
        )
        from deeptutor.services.rag.library_search_client import from_env as library_search_client

        metadata_files = {
            library.ref: library.raw.parent / "metadata.json" for library in self._opened
        }
        entries = {
            library.ref: document_registry(metadata_files[library.ref]) for library in self._opened
        }
        ids_by_path = {
            ref: {str(entry["path"]): document_id for document_id, entry in docs.items()}
            for ref, docs in entries.items()
        }
        labels = {
            library.ref: ensure_library_label(metadata_files[library.ref])
            for library in self._opened
        }
        payload = {
            "schema_version": "lib.search.v2",
            "library_ids": list(labels.values()),
            "plan": {
                "question": texts[0] if texts else "",
                "keyword_queries": [
                    {
                        "query": text,
                        "lane": f"own-{index}",
                        "recall_count": _PER_QUERY,
                        "document_keys": [
                            ids_by_path[library.ref][key]
                            for library in self._opened
                            for key in library.documents
                        ],
                        "document_weights": {},
                    }
                    for index, text in enumerate(texts)
                ]
                or [
                    {
                        "query": " ",
                        "lane": "own-fallback",
                        "recall_count": _PER_QUERY,
                        "document_keys": [],
                        "document_weights": {},
                    }
                ],
                "vector_mode": "disabled",
                "merge_mode": "keyword_groups",
                "keyword_group_cap": OWN_POOL,
                "candidate_cap": min(300, OWN_POOL + len(additional_chunk_ids)),
                "additional_chunk_ids": list(dict.fromkeys(additional_chunk_ids)),
            },
            "document_keys": [
                ids_by_path[library.ref][key]
                for library in self._opened
                for key in library.documents
            ],
            "exclude_chunk_ids": list(exclude_chunk_ids),
            "exclude_content_hashes": list(exclude_content_hashes),
            "limit": min(100, OWN_POOL * len(self._opened) * 2),
        }
        requests = []
        for library in self._opened:
            selected_ids = [ids_by_path[library.ref][key] for key in library.documents]
            # Empty request.document_keys / None query.document_keys means all documents (maxItems=100).
            all_docs = len(selected_ids) >= len(entries[library.ref])
            document_keys = [] if all_docs else selected_ids[:100]
            query_document_keys = None if all_docs else document_keys
            plan = dict(payload["plan"])
            plan["keyword_queries"] = [
                {**item, "document_keys": query_document_keys} for item in plan["keyword_queries"]
            ]
            requests.append(
                {
                    **payload,
                    "library_ids": [labels[library.ref]],
                    "document_keys": document_keys,
                    "plan": plan,
                }
            )

        async def search_one(request: dict[str, Any]) -> dict[str, Any] | Exception:
            started = asyncio.get_running_loop().time()
            try:
                async with asyncio.timeout(timeout):
                    return await library_search_client(timeout=max(timeout, 0.01)).search(request)
            except (LibrarySearchServiceError, TimeoutError) as exc:
                if asyncio.get_running_loop().time() - started >= min(timeout * 0.5, _STEP_SECONDS):
                    return TimeoutError()
                return exc

        by_label = {labels[library.ref]: library for library in self._opened}
        collected = completed_rows if completed_rows is not None else []
        tasks = [asyncio.create_task(search_one(request)) for request in requests]
        try:
            for finished in asyncio.as_completed(tasks):
                response = await finished
                if isinstance(response, Exception):
                    logger.warning("own_library_service_failed type=%s", type(response).__name__)
                    reason = _reason(response)
                    if result.failure != "search_timeout":
                        result.failure = reason
                    continue
                if response.get("degradations"):
                    if result.failure != "search_timeout":
                        result.failure = "search_failed"
                for value in response["results"]:
                    library = by_label[value["library_id"]]
                    row = project_passage(value, library_ref=library.ref)
                    paths_by_id = {
                        document_id: str(entry["path"])
                        for document_id, entry in entries[library.ref].items()
                    }
                    row["document_key"] = paths_by_id[row["document_key"]]
                    if is_held(row):
                        result.held = True
                        continue
                    collected.append((library, row))
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if (
            not collected
            and not result.held
            and (exclude_chunk_ids or exclude_content_hashes)
            and requests
        ):
            for request in requests:
                probe = {
                    **request,
                    "exclude_chunk_ids": [],
                    "exclude_content_hashes": [],
                    "limit": 1,
                    "plan": {
                        **request["plan"],
                        "candidate_cap": 1,
                        "additional_chunk_ids": [],
                    },
                }
                response = await search_one(probe)
                if isinstance(response, Exception):
                    continue
                if response["results"]:
                    result.held = True
                    break
        return _group_rows(collected)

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
            from deeptutor.knowledge.document_registry import document_registry
            from deeptutor.services.rag.library_search_client import from_env
            from deeptutor.services.rag.library_search_readers import (
                _library_id,
                _run,
                passage_row,
                read_documents,
            )

            metadata_file = library.directory / "metadata.json"
            paths = (
                {
                    doc_id: str(entry.get("path") or doc_id)
                    for doc_id, entry in document_registry(metadata_file).items()
                }
                if metadata_file.is_file()
                else {}
            )
            ordered_keys = sorted(
                read_documents(library.directory),
                key=lambda doc_id: paths.get(doc_id, doc_id),
            )
            label = _library_id(library.directory)

            async def fetch_all() -> list[dict[str, Any]]:
                import httpx

                client = from_env()
                found_rows: list[dict[str, Any]] = []
                semaphore = asyncio.Semaphore(8)
                async with httpx.AsyncClient(
                    transport=client.transport,
                    timeout=client.timeout,
                    trust_env=False,
                ) as http:
                    headers = {"Authorization": f"Bearer {client.token}"}
                    url = f"{client.url}/internal/lib/read"

                    async def fetch_one(document_key: str) -> list[dict[str, Any]]:
                        doc_rows: list[dict[str, Any]] = []
                        cursor: int | None = None
                        digest: str | None = None
                        async with semaphore:
                            while True:
                                response = await http.post(
                                    url,
                                    json={
                                        "schema_version": "lib.read.v1",
                                        "kind": "document_passages",
                                        "library_id": label,
                                        "document_key": str(document_key),
                                        "source_digest": digest,
                                        "start_ordinal": cursor,
                                        "direction": "forward",
                                        "section_contains": [],
                                        "text_prefix_contains": [],
                                        "limit": 500,
                                    },
                                    headers=headers,
                                )
                                if response.is_error:
                                    raise LibrarySearchServiceError(
                                        f"read_http_{response.status_code}"
                                    )
                                body = response.json()
                                digest = body["source_digest"]
                                doc_rows.extend(
                                    row
                                    for item in body["passages"]
                                    if is_other(
                                        str((row := passage_row(item)).get("content") or "")
                                    )
                                )
                                if not body["truncated"]:
                                    return doc_rows
                                cursor = int(body["next_start_ordinal"]) + 1

                    for doc_rows in await asyncio.gather(*(fetch_one(key) for key in ordered_keys)):
                        found_rows.extend(doc_rows)
                return found_rows

            rows = _run(fetch_all())
            more = max(0, len(rows) - _MAX_READ)
            return [
                _labelled(library, pipeline._as_candidate(row, "")) for row in rows[:_MAX_READ]
            ], more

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
        entries: list[tuple[str, dict[str, Any]]] = []
        by_library: dict[str, tuple[_OpenLibrary, list[dict[str, Any]]]] = {}
        for passage in ranked:
            for row in passage["_copies"]:
                library = row["_library"]
                candidate = dict(row["_row"], score=passage["score"])
                by_library.setdefault(library.ref, (library, []))[1].append(candidate)
                entries.append((library.ref, candidate))
        for library, candidates in by_library.values():
            pipeline._attach_section_headers(library.directory, candidates)
        return [pipeline._source(candidate) | {"library_ref": ref} for ref, candidate in entries]


def _group_rows(collected: Sequence[tuple[_OpenLibrary, dict[str, Any]]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for library, row in collected:
        groups.setdefault(content_hash(row["content"]), []).append(_labelled(library, row))
    ranked_groups = []
    for copies in groups.values():
        copies.sort(key=lambda item: (item["score"] is None, -(item["score"] or 0.0)))
        ranked_groups.append(dict(copies[0], score=copies[0]["score"], _copies=copies))
    ranked_groups.sort(key=lambda item: (item["score"] is None, -(item["score"] or 0.0)))
    return ranked_groups[:OWN_POOL]


def _labelled(library: _OpenLibrary, row: dict[str, Any]) -> dict[str, Any]:
    return dict(row, _library=library, _row=row)


def _reason(error: Exception) -> str:
    return "search_timeout" if isinstance(error, TimeoutError) else "search_failed"
