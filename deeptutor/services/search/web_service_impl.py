"""Runtime facade over the web service's registered sources."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from itertools import chain, zip_longest
import logging
import re

from .sources import default_specs, source_for
from .sources._http import exception_error, is_plain_url
from .sources.arxiv import SOURCE_ID as ARXIV
from .sources.github import SOURCE_ID as GITHUB
from .sources.github import deployment_credentials
from .sources.web import SOURCE_ID as WEB
from .sources.zotero import SOURCE_ID as ZOTERO
from .web_service import (
    RESEARCH_TIMEOUT_S,
    SEARCH_MAX_RESULTS,
    CredentialResolver,
    ErrorCode,
    FetchQuery,
    Hit,
    Page,
    RuntimeCredentials,
    SearchQuery,
    SearchResponse,
    SourceInfo,
    SourceSpec,
    SourceStatus,
    WebServiceError,
)

logger = logging.getLogger(__name__)

# Codes the published table reserves for fetch; a search reports them as upstream.
_FETCH_ONLY: frozenset[ErrorCode] = frozenset(
    {"disallowed_host", "too_large", "not_pdf", "unreadable"}
)
_BETTER_READERS = frozenset({GITHUB, ARXIV})
_README = re.compile(r"readme(?:[^/]*\.(?:md|txt)|\.rst)?", re.IGNORECASE)


def has_main_content(page: Page) -> bool:
    """Whether a special source read what its web page is about: the README or the paper."""
    if page.source_id == GITHUB:
        return any(
            _README.fullmatch(row.path) and (row.text or "").strip() for row in page.files or []
        )
    return bool(page.pages)


class WebServiceFacade:
    """Route searches and fetches to sources and normalize their failures.

    ``credential_resolver`` supplies the current account's credentials; a
    source it returns None for falls back to the deployment's own. An account
    source also needs ``account_configured``, without which it stays unconfigured.
    A caller with its own time limit passes it as ``deadline`` (event loop time),
    so that its searches do not take arXiv queue places they cannot use.
    """

    def __init__(
        self,
        credential_resolver: CredentialResolver | None = None,
        specs: dict[str, SourceSpec] | None = None,
        *,
        account_configured: Callable[[str], bool] = lambda _source_id: False,
        deadline: float | None = None,
    ) -> None:
        self._resolver = credential_resolver
        self.specs = (
            default_specs(account_configured=account_configured, deadline=deadline)
            if specs is None
            else specs
        )

    async def _credentials(self, source_id: str) -> RuntimeCredentials | None:
        if self._resolver and (creds := await self._resolver(source_id)) is not None:
            return creds
        return deployment_credentials() if source_id == GITHUB else None

    async def list_sources(self) -> list[SourceInfo]:
        return [
            SourceInfo(
                source_id=spec.id,
                kind="both" if len(spec.kinds) == 2 else "search" if spec.search else "fetch",
                configured=_is_configured(spec),
                needs_credentials=spec.id == ZOTERO,
                limits=spec.limits,
            )
            for spec in self.specs.values()
        ]

    async def _search_source(
        self, source_id: str, query: SearchQuery
    ) -> tuple[list[Hit], ErrorCode | None]:
        spec = self.specs.get(source_id)
        if spec is None or spec.search is None:
            return [], "bad_request"
        try:
            if not spec.configured():
                return [], "unconfigured"
            hits = await spec.search(query, await self._credentials(source_id))
        except Exception as exc:
            code = exception_error(exc)
            _log_failure("search", source_id, code, exc)
            return [], "upstream_error" if code in _FETCH_ONLY else code
        return hits[: min(query.limit, spec.limits.max_results or SEARCH_MAX_RESULTS)], None

    async def search(self, query: SearchQuery) -> SearchResponse:
        if len(set(query.sources)) != len(query.sources):
            raise WebServiceError(query.sources[0], "bad_request")
        found: list[list[Hit]] = []
        statuses: list[SourceStatus] = []
        for source_id in query.sources:
            hits, code = await self._search_source(source_id, query)
            found.append(hits)
            statuses.append(
                SourceStatus(source_id=source_id, status="error" if code else "ok", error_code=code)
            )
        # One hit from each source in turn, so the first source cannot use up the limit.
        merged = [hit for hit in chain.from_iterable(zip_longest(*found)) if hit is not None]
        return SearchResponse(results=merged[: query.limit], per_source=statuses)

    async def fetch(self, query: FetchQuery) -> Page:
        source_id = source_for(query.ref or query.url or "")
        if source_id in _BETTER_READERS and is_plain_url(query):
            return await self._fetch_plain_url(source_id, query)
        return await self._fetch_from(source_id, query)

    async def _fetch_plain_url(self, source_id: str, query: FetchQuery) -> Page:
        """Read a web address through its special source, or else as a web page.

        The caller never chose the special source, so it must not fail where the
        plain page would have worked. If both fail, what the special source did
        read is returned, and with nothing read its error is reported. The two
        attempts share one time budget; see ``fetch_budget``.
        """
        deadline = asyncio.get_running_loop().time() + RESEARCH_TIMEOUT_S
        page: Page | None = None
        code: ErrorCode | None = None
        try:
            page = await self._fetch_from(source_id, query)
        except WebServiceError as exc:
            code = exc.source_status.error_code
            if code in {"bad_request", "disallowed_host"} or (
                source_id == GITHUB and code == "not_found"
            ):
                raise
        if page and has_main_content(page):
            return page
        try:
            async with asyncio.timeout_at(deadline):
                return await self._fetch_from(WEB, query)
        except (WebServiceError, TimeoutError):
            pass
        files = (page.files or []) if page else []
        if page and (page.text or any(row.status == "read" for row in files)):
            return page
        if code is None:
            codes = [row.error_code for row in files]
            code = "rate_limited" if "rate_limited" in codes else next(iter(codes), None)
        raise WebServiceError(source_id, code or "upstream_error")

    async def _fetch_from(self, source_id: str, query: FetchQuery) -> Page:
        target = query.ref or query.url or ""
        spec = self.specs.get(source_id)
        if spec is None or spec.fetch is None:
            raise WebServiceError(source_id, "bad_request")
        try:
            # The web source's flag describes its search provider; reading a page
            # needs none, and must keep working where search is switched off.
            if source_id != WEB and not spec.configured():
                raise WebServiceError(source_id, "unconfigured")
            return await spec.fetch(target, query, await self._credentials(source_id))
        except Exception as exc:
            code = exception_error(exc)
            _log_failure("fetch", source_id, code, exc)
        # Raised outside the handler: ``from None`` only hides the original from
        # tracebacks, while __context__ would still reach a header or a key.
        raise WebServiceError(source_id, code)


def _is_configured(spec: SourceSpec) -> bool:
    """Report a source whose settings cannot be read as unconfigured, not as a failed list."""
    try:
        return spec.configured()
    except Exception as exc:
        _log_failure("configuration check", spec.id, "unconfigured", exc)
        return False


def _log_failure(operation: str, source_id: str, code: ErrorCode, exc: Exception) -> None:
    logger.info(
        "web service %s failed: source=%s error=%s type=%s",
        operation,
        source_id,
        code,
        type(exc).__name__,
    )
