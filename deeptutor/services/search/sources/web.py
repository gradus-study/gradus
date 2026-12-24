"""General web source: the configured search provider, and Jina Reader for pages.

The search package and its settings are imported inside functions: loading the
service must not load every search provider with it.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import page_reader
from ..web_service import (
    RESEARCH_TIMEOUT_S,
    WEB_LIMITS,
    WEB_MAX_RESULTS,
    ErrorCode,
    FetchQuery,
    Hit,
    Page,
    RuntimeCredentials,
    SearchQuery,
    SourceSpec,
    WebServiceError,
)
from ._http import ClientFactory, exception_error, status_code_error, text_field

SOURCE_ID = "web"
_UNCONFIGURED = frozenset({"web_search_disabled", "search_provider_not_configured"})


def search_configured() -> bool:
    """Whether web search is switched on and its provider has what it needs."""
    from deeptutor.services import search
    from deeptutor.services.config import NONE_SEARCH_PROVIDER

    if not search._get_web_search_config().get("enabled", True):
        return False
    resolved = search.resolve_search_runtime_config()
    return resolved.provider != NONE_SEARCH_PROVIDER and resolved.status == "ok"


def _hit(row: Any) -> Hit | None:
    if not isinstance(row, dict) or not text_field(row.get("url")):
        return None
    content = text_field(row.get("content"))
    score = row.get("score")
    return Hit(
        source_id=SOURCE_ID,
        url=text_field(row["url"]),
        title=text_field(row.get("title")),
        snippet=text_field(row.get("snippet")) or content,
        published=text_field(row.get("date")) or None,
        content=content or None,
        # Providers without a score report 0.0, which would read as "irrelevant".
        score=float(score) if isinstance(score, (int, float)) and score else None,
    )


class _ObservedReader:
    """Jina Reader that records why a read failed.

    fetch_url_as_markdown reports failures as prose for the model; the reader
    is where the exception type and HTTP status are still available.
    """

    def __init__(self, reader: Any, too_large: type[Exception]) -> None:
        self._reader = reader
        self._too_large = too_large
        self.error_code: ErrorCode = "upstream_error"

    async def read(self, url: str, client: Any, **options: Any) -> Any:
        try:
            result = await self._reader.read(url, client, **options)
        except self._too_large:
            self.error_code = "too_large"
            raise
        except (ValueError, httpx.InvalidURL):
            self.error_code = "bad_request"
            raise
        except Exception as exc:
            self.error_code = exception_error(exc)
            raise
        status = result[1].status_code
        if not 200 <= status < 300:
            self.error_code = status_code_error(status)
        return result


class WebSource:
    def __init__(self, client_factory: ClientFactory | None = None) -> None:
        self._client_factory = client_factory

    async def search(self, q: SearchQuery, creds: RuntimeCredentials | None) -> list[Hit]:
        from deeptutor.services import search

        result = await asyncio.to_thread(
            search.web_search, q.query, max_results=min(q.limit, WEB_MAX_RESULTS)
        )
        code = result.get("error_code")
        if code:
            raise WebServiceError(
                SOURCE_ID, "unconfigured" if code in _UNCONFIGURED else "upstream_error"
            )
        # Perplexity may return its sources as citations only.
        rows = result.get("search_results") or result.get("citations") or []
        return [hit for row in rows if (hit := _hit(row))]

    async def fetch(
        self, ref_or_url: str, opts: FetchQuery, creds: RuntimeCredentials | None
    ) -> Page:
        # The reader limits its own requests; this also covers host resolution.
        async with asyncio.timeout(RESEARCH_TIMEOUT_S):
            return await self._read(ref_or_url, opts)

    async def _read(self, ref_or_url: str, opts: FetchQuery) -> Page:
        # Same trimming as the reader, so the host checked here is the host read.
        url = ref_or_url.strip().strip("`\"'")
        try:
            parsed = urlsplit(url)
            host, _ = parsed.hostname, parsed.port
            if parsed.scheme not in page_reader.ALLOWED_SCHEMES or not host:
                raise WebServiceError(SOURCE_ID, "bad_request")
            # Resolving blocks, so it runs off the event loop.
            blocked = await asyncio.to_thread(page_reader._is_disallowed_host, host)
        except ValueError:
            raise WebServiceError(SOURCE_ID, "bad_request") from None
        host_checked = False

        def host_verdict(_host: str) -> bool:
            nonlocal host_checked
            host_checked = True
            return blocked

        reader = _ObservedReader(page_reader.JinaReader(), page_reader.ResponseTooLargeError)
        factory = self._client_factory
        outcome = await page_reader.fetch_url_as_markdown(
            url,
            max_chars=opts.max_chars,
            client_factory=(lambda **_options: factory()) if factory else None,
            host_validator=host_verdict,
            page_reader=reader,
        )
        if not outcome.ok:
            if not host_checked:  # refused while parsing the URL
                raise WebServiceError(SOURCE_ID, "bad_request")
            raise WebServiceError(SOURCE_ID, "disallowed_host" if blocked else reader.error_code)
        return Page(
            source_id=SOURCE_ID,
            url=outcome.url or url,
            title=outcome.title,
            text=outcome.markdown,
            content_type="text/markdown",
            truncated=outcome.truncated,
        )

    def spec(self) -> SourceSpec:
        return SourceSpec(
            id=SOURCE_ID,
            kinds=frozenset({"search", "fetch"}),
            configured=search_configured,
            limits=WEB_LIMITS,
            search=self.search,
            fetch=self.fetch,
        )
