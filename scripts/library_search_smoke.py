"""Smoke-check every library in the library search service after deployment."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import sys
import time
from typing import Any

from deeptutor.services.rag.library_search_client import (
    LibrarySearchClient,
    LibrarySearchServiceError,
    from_env,
)

READ_SCHEMA = "lib.read.v1"
SEARCH_SCHEMA = "lib.search.v2"
DEFAULT_WAIT_TIMEOUT = 300.0
POLL_INTERVAL = 1.0
QUERY_TERMS = 8
PASSAGE_SCAN_LIMIT = 20
SEARCH_LIMIT = 50


class SmokeFailure(RuntimeError):
    """The service could not be smoke-checked at all."""


@dataclass(frozen=True)
class LibraryResult:
    """One library's smoke-check outcome."""

    library_id: str
    hits: int = 0
    vector: bool = False
    score: bool = False
    passed: bool = False


def _now() -> float:
    return time.monotonic()


async def _pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def wait_for_ready(client: LibrarySearchClient, wait_timeout: float) -> dict[str, Any]:
    """Verify contract versions and wait until the service finishes loading.

    Args:
        client: Backend client for the library search service.
        wait_timeout: Total seconds to wait while ``service_state`` is ``loading``.

    Returns:
        The verified status payload once the service reports ``ready``.

    Raises:
        SmokeFailure: The service stayed in ``loading`` past the timeout.
        LibrarySearchServiceError: The service was unreachable or reported a different contract.
    """
    deadline = _now() + max(0.0, wait_timeout)
    while True:
        status = await client.verify_service_compatibility()
        if status["service_state"] == "ready":
            return status
        remaining = deadline - _now()
        if remaining <= 0:
            raise SmokeFailure("service_loading_timeout")
        await _pause(min(POLL_INTERVAL, remaining))


def search_query(text: str) -> str:
    """Take a few leading non-whitespace words from a passage as a deterministic query."""
    return " ".join(text.split()[:QUERY_TERMS])


async def _probe_passage(client: LibrarySearchClient, library_id: str) -> tuple[str, str] | None:
    inventory = await client.read(
        {
            "schema_version": READ_SCHEMA,
            "kind": "documents",
            "library_id": library_id,
            "limit": 1,
        }
    )
    if not inventory["documents"]:
        return None
    document_key = inventory["documents"][0]["document_key"]
    page = await client.read(
        {
            "schema_version": READ_SCHEMA,
            "kind": "document_passages",
            "library_id": library_id,
            "document_key": document_key,
            "limit": PASSAGE_SCAN_LIMIT,
        }
    )
    if not page["passages"]:
        return None
    longest_text = ""
    longest_length = -1
    for row in page["passages"]:
        text = row["passage"]["text"]
        length = len(text.split())
        if length >= QUERY_TERMS:
            return document_key, text
        if length > longest_length:
            longest_text = text
            longest_length = length
    return document_key, longest_text


def _search_request(library_id: str, query: str) -> dict[str, Any]:
    return {
        "schema_version": SEARCH_SCHEMA,
        "library_ids": [library_id],
        "plan": {
            "question": query,
            "keyword_queries": [{"query": query, "lane": "smoke"}],
            "vector_mode": "eligible_documents",
            "candidate_cap": SEARCH_LIMIT,
        },
        "limit": SEARCH_LIMIT,
    }


async def check_library(
    client: LibrarySearchClient, library_id: str, *, require_vectors: bool
) -> LibraryResult:
    """Search one library using a passage from its first document."""
    try:
        sampled = await _probe_passage(client, library_id)
        if sampled is None:
            return LibraryResult(library_id)
        document_key, text = sampled
        query = search_query(text)
        if not query:
            return LibraryResult(library_id)
        response = await client.search(_search_request(library_id, query))
    except LibrarySearchServiceError:
        return LibraryResult(library_id)
    results = response["results"]
    hits = len(results)
    has_vector = any(row["vector_rank"] is not None for row in results)
    has_score = any(row["match_score"] is not None for row in results)
    contains_source = any(row["document_key"] == document_key for row in results)
    passed = hits > 0 and contains_source
    if require_vectors:
        passed = passed and has_vector and has_score
    return LibraryResult(library_id, hits=hits, vector=has_vector, score=has_score, passed=passed)


def _format_result(result: LibraryResult) -> str:
    return (
        f"{result.library_id} hits={result.hits} "
        f"vector={'yes' if result.vector else 'no'} "
        f"score={'yes' if result.score else 'no'} "
        f"result={'pass' if result.passed else 'fail'}"
    )


async def _check_all(
    client: LibrarySearchClient,
    *,
    libraries: list[str],
    require_vectors: set[str],
    wait_timeout: float,
) -> int:
    status = await wait_for_ready(client, wait_timeout)
    selected = libraries or [row["library_id"] for row in status["libraries"]]
    missing = sorted(require_vectors - set(selected))
    if missing:
        raise SmokeFailure("required_vectors_not_selected:" + ",".join(missing))
    results = [
        await check_library(client, library_id, require_vectors=library_id in require_vectors)
        for library_id in selected
    ]
    for result in results:
        print(_format_result(result))
    failed = sum(1 for result in results if not result.passed)
    print(f"summary libraries={len(results)} passed={len(results) - failed} failed={failed}")
    return 1 if failed else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wait-timeout",
        type=float,
        default=DEFAULT_WAIT_TIMEOUT,
        metavar="SECONDS",
        help="total seconds to wait while the service is still loading (default: 300)",
    )
    parser.add_argument(
        "--libraries",
        nargs="+",
        action="extend",
        default=None,
        metavar="LIBRARY_ID",
        help="only check these library ids; defaults to every library in the service",
    )
    parser.add_argument(
        "--require-vectors",
        nargs="+",
        action="extend",
        default=None,
        metavar="LIBRARY_ID",
        help="libraries whose results must include a vector hit and a rerank score",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the smoke check and return 0 when every checked library passes."""
    args = _parser().parse_args(argv)
    libraries = list(dict.fromkeys(args.libraries or []))
    require_vectors = set(args.require_vectors or [])
    try:
        client = from_env()
        return asyncio.run(
            _check_all(
                client,
                libraries=libraries,
                require_vectors=require_vectors,
                wait_timeout=args.wait_timeout,
            )
        )
    except (LibrarySearchServiceError, SmokeFailure) as exc:
        print(f"library search smoke failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
