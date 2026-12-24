"""Exa search: page excerpts chosen for the query (https://exa.ai/docs/reference/search).

Used only by the default chain (``auto``), which holds its key, pauses and monthly budget.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import math
from typing import Any

import requests

from ..base import BaseSearchProvider, ProviderHTTPError
from ..types import Citation, SearchResult, WebSearchResponse
from . import register_provider

#: ``lite`` was as relevant as ``auto`` in our comparison, and is faster and cheaper.
SEARCH_TYPE = "lite"
#: Per page. Enough for the judge's first lines and one complete explanation.
EXCERPT_CHARS = 1200
SNIPPET_CHARS = 300


def _shorten(text: str, limit: int) -> str:
    """Cut at a line or word end where one is near the limit."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    for mark in ("\n", " "):
        end = cut.rfind(mark)
        if end >= limit * 0.7:
            cut = cut[:end]
            break
    return cut.rstrip() + "…"


def _excerpt(row: dict[str, Any]) -> str:
    parts = row.get("highlights")
    if not isinstance(parts, list):
        return ""
    # Exa treats maxCharacters as a hint: single pages came back three times as long.
    return _shorten("\n...\n".join(part for part in parts if isinstance(part, str)), EXCERPT_CHARS)


def _cost(payload: dict[str, Any]) -> float | None:
    costs = payload.get("costDollars")
    total = costs.get("total") if isinstance(costs, dict) else None
    if isinstance(total, bool) or not isinstance(total, (int, float)):
        return None
    return float(total) if math.isfinite(total) and total >= 0 else None


@register_provider("exa")
class ExaProvider(BaseSearchProvider):
    """Neural web search that returns the passages of a page that match the query."""

    description = "Web search with page excerpts"
    BASE_URL = "https://api.exa.ai/search"
    API_KEY_ENV_VARS = ("EXA_API_KEY",)

    def search(
        self, query: str, max_results: int = 5, timeout: float = 10, **kwargs: Any
    ) -> WebSearchResponse:
        # Only the query leaves: no user identifier, account or conversation id.
        response = requests.post(
            self.BASE_URL,
            proxies={"http": self.proxy, "https": self.proxy} if self.proxy else None,
            headers={"x-api-key": self.api_key},
            json={
                "query": query,
                "type": SEARCH_TYPE,
                "numResults": max(1, min(int(max_results), 10)),
                "contents": {"highlights": {"maxCharacters": EXCERPT_CHARS}},
            },
            timeout=timeout,
            allow_redirects=False,  # a redirect would carry the key to another host
        )
        if response.status_code != 200:
            # The reply body may repeat the query, so only the status is reported.
            raise ProviderHTTPError(
                f"Exa API returned HTTP {response.status_code}.", response.status_code
            )
        payload = response.json()
        rows = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ValueError("Exa response is missing a results list.")
        citations: list[Citation] = []
        results: list[SearchResult] = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("url"), str):
                continue
            url, excerpt = row["url"], _excerpt(row)
            title = str(row.get("title") or "").strip() or url
            date = str(row.get("publishedDate") or "")
            snippet = _shorten(excerpt, SNIPPET_CHARS)
            results.append(
                SearchResult(title=title, url=url, snippet=snippet, date=date, content=excerpt)
            )
            number = len(results)
            citations.append(
                Citation(
                    id=number,
                    reference=f"[{number}]",
                    url=url,
                    title=title,
                    snippet=snippet,
                    date=date,
                    content=excerpt,
                )
            )
        return WebSearchResponse(
            query=query,
            answer="",
            provider="exa",
            model=f"exa-{SEARCH_TYPE}",
            citations=citations,
            search_results=results,
            usage={"cost": _cost(payload)},
            metadata={"finish_reason": "stop"},
        )
