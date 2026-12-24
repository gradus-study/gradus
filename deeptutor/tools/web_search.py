# Modified by the Gradus project, 2026.
"""Turn the web service's hits into the ``web_search`` tool's cited answer.

The service returns hits only. The answer, the numbered citations and the saved
result file belong to this side, together with the wording of a failure.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
from pathlib import Path
from typing import Any

from deeptutor.services.config import (
    NONE_SEARCH_PROVIDER,
    PROJECT_ROOT,
    ResolvedSearchConfig,
    load_config_with_main,
    resolve_search_runtime_config,
    search_missing_credential,
    supported_search_providers_hint,
)
from deeptutor.services.search.consolidation import AnswerConsolidator
from deeptutor.services.search.types import Citation, SearchResult, WebSearchResponse
from deeptutor.services.search.web_service import Hit, SearchQuery
from deeptutor.services.search.web_service_impl import WebServiceFacade

logger = logging.getLogger(__name__)


def _settings() -> tuple[ResolvedSearchConfig, dict[str, Any]]:
    try:
        config = load_config_with_main("main.yaml", PROJECT_ROOT)
        section = config.get("tools", {}).get("web_search", {})
    except Exception as exc:
        logger.debug("Could not load the web search settings: %s", type(exc).__name__)
        section = {}
    return resolve_search_runtime_config(), section


def _unconfigured(
    query: str, resolved: ResolvedSearchConfig, section: dict[str, Any]
) -> dict[str, Any]:
    """Say which setting to change; the service only reports that one is missing."""
    provider = resolved.provider
    if not section.get("enabled", True):
        provider, code = "disabled", "web_search_disabled"
        answer = "Web search is disabled by system configuration."
    elif resolved.unsupported_provider:
        problem = (
            f"Search provider `{provider}` was removed or deprecated. Please choose another provider"
            if resolved.deprecated_provider
            else f"Unknown search provider `{provider}`. Supported providers"
        )
        raise ValueError(f"{problem}: {supported_search_providers_hint()}.")
    elif provider == NONE_SEARCH_PROVIDER:
        code = "search_provider_not_configured"
        answer = (
            "Web search is enabled but no search provider is configured. "
            "Open Settings > Search and configure a search provider."
        )
    else:
        missing = search_missing_credential(provider, resolved.api_key, resolved.base_url)
        raise ValueError(
            f"{provider} is not configured: {missing or 'a credential'} is required. "
            "Configure a search provider in Settings > Search."
        )
    return {
        "timestamp": datetime.now().isoformat(),
        "query": query,
        "answer": answer,
        "citations": [],
        "search_results": [],
        "provider": provider,
        "error_code": code,
    }


def _response(query: str, provider: str, hits: list[Hit]) -> WebSearchResponse:
    return WebSearchResponse(
        query=query,
        answer="",
        provider=provider,
        model=provider,
        citations=[
            Citation(
                id=number,
                reference=f"[{number}]",
                url=hit.url,
                title=hit.title or hit.url,
                snippet=hit.snippet,
                date=hit.published or "",
                content=hit.content or "",
            )
            for number, hit in enumerate(hits, 1)
        ],
        search_results=[
            SearchResult(
                title=hit.title or hit.url,
                url=hit.url,
                snippet=hit.snippet,
                date=hit.published or "",
                content=hit.content or "",
                score=hit.score or 0.0,
            )
            for hit in hits
        ],
    )


def _save(result: dict[str, Any], output_dir: str, provider: str) -> str:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"search_{provider}_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return str(path)


async def web_search(query: str, output_dir: str | None = None) -> dict[str, Any]:
    """Search the web and return the answer, its citations and the raw results.

    ``provider`` in the result is the configured one. The service does not say
    when it had to fall back to another.
    """
    resolved, section = await asyncio.to_thread(_settings)
    hits: list[Hit] = []
    if query.strip():
        found = await WebServiceFacade().search(
            SearchQuery(query=query, limit=resolved.max_results)
        )
        code = found.per_source[0].error_code
        if code == "unconfigured":
            return _unconfigured(query, resolved, section)
        if code:
            raise RuntimeError(f"web search failed: {code}")
        hits = found.results
    response = AnswerConsolidator(
        custom_template=section.get("consolidation_template") or None,
        max_results=resolved.max_results,
    ).consolidate(_response(query, resolved.provider, hits))
    result = response.to_dict()
    if output_dir:
        result["result_file"] = await asyncio.to_thread(
            _save, result, output_dir, resolved.provider
        )
    return result
