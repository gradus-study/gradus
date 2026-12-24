"""Search arXiv through the web service for the ``paper_search`` tool."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from deeptutor.services.search.web_service import (
    ARXIV_MAX_RESULTS,
    Hit,
    SearchQuery,
    WebServiceError,
)
from deeptutor.services.search.web_service_impl import WebServiceFacade


def _paper(hit: Hit) -> dict[str, Any]:
    published = datetime.fromisoformat(hit.published) if hit.published else None
    identifier = (hit.ref or "").removeprefix("arxiv:")
    return {
        "title": hit.title,
        "authors": hit.authors or [],
        "year": published.year if published else "?",
        "abstract": hit.snippet,
        "url": hit.url,
        "arxiv_id": re.sub(r"v\d+$", "", identifier),
        "published": published.isoformat() if published else "",
    }


async def search_papers(
    query: str,
    max_results: int = 3,
    years_limit: int | None = 3,
    sort_by: str = "relevance",
    *,
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    """Return arXiv papers as tool rows; a failed search raises WebServiceError."""
    if not (query or "").strip():
        return []
    since_year = datetime.now().year - int(years_limit) if years_limit else None
    response = await WebServiceFacade(deadline=deadline).search(
        SearchQuery(
            query=query.strip(),
            sources=["arxiv"],
            limit=max(1, min(int(max_results), ARXIV_MAX_RESULTS)),
            since_year=since_year if since_year and since_year > 0 else None,
            sort="date" if sort_by == "date" else "relevance",
        )
    )
    status = response.per_source[0]
    if status.error_code:
        raise WebServiceError(status.source_id, status.error_code)
    return [_paper(hit) for hit in response.results]
