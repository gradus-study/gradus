"""arXiv source: preprint search, and reading a paper's metadata and PDF."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import hashlib
import logging
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.parse import quote, urlencode

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from deeptutor.services.path_service import get_path_service
from deeptutor.services.research.primitives import arxiv_id, read_pdf

from ..web_service import (
    ARXIV_LIMITS,
    ARXIV_MAX_BYTES,
    ARXIV_MAX_RESULTS,
    ARXIV_MIN_INTERVAL_S,
    RESEARCH_TIMEOUT_S,
    FetchQuery,
    Hit,
    Page,
    PageImage,
    PageText,
    RuntimeCredentials,
    SearchQuery,
    SourceSpec,
    WebServiceError,
)
from ._http import (
    ClientFactory,
    download,
    exception_error,
    fetch_budget,
    is_plain_url,
    research_client,
    split_web_url,
)

logger = logging.getLogger(__name__)

SOURCE_ID = "arxiv"
REF_PREFIX = "arxiv:"
HOSTS = frozenset({"arxiv.org", "export.arxiv.org"})
_PAGE_HOSTS = HOSTS | {"www.arxiv.org"}
_API = "https://export.arxiv.org/api/query?"
_ATOM = "{http://www.w3.org/2005/Atom}"
_FEED_MAX_BYTES = 2 * 1024 * 1024
_QUERY_MAX_CHARS = 1000
_YEAR_FETCH_CAP = 30  # extra rows, because the year filter runs after the search
_REQUEST_ROOM_S = 10.0  # left for the request itself after queueing
_PDF_READ_MAX_PAGES = 500  # longer documents belong in a knowledge base

# One clock for the whole process: arXiv limits the client, not each caller.
_API_LOCK = threading.Lock()
_NEXT_API = 0.0


def owns_url(url: str) -> bool:
    """Whether a URL is an arXiv abstract or PDF page; listings are plain web pages."""
    parsed = split_web_url(url)
    return (
        parsed is not None
        and parsed.hostname in _PAGE_HOSTS
        and re.match(r"/(?:abs|pdf)/.", parsed.path) is not None
    )


def _paper_id(target: str) -> str:
    """Return the canonical id in a ref or URL, keeping any version."""
    value = target.strip()
    if value.lower().startswith(REF_PREFIX):
        value = value[len(REF_PREFIX) :].strip()
    if owns_url(value):
        parsed = split_web_url(value)
        value = re.sub(r"^/(?:abs|pdf)/", "", parsed.path if parsed else "").strip("/")
    # The API answers with the archive only: math.GT/0309136 is math/0309136.
    value = re.sub(r"^([a-z-]+)\.[A-Z]{2}/", r"\1/", value)
    try:
        return arxiv_id(value)
    except ValueError:
        raise WebServiceError(SOURCE_ID, "bad_request") from None


def _unversioned(identifier: str) -> str:
    return re.sub(r"v\d+$", "", identifier)


def _parse_feed(raw: bytes) -> list[Hit]:
    try:
        root = ET.fromstring(raw, forbid_dtd=True)
    except (ET.ParseError, DefusedXmlException, ValueError):
        raise WebServiceError(SOURCE_ID, "upstream_error") from None
    if root.tag != _ATOM + "feed":
        raise WebServiceError(SOURCE_ID, "upstream_error")
    hits = []
    for entry in root.findall(_ATOM + "entry"):
        entry_id = entry.findtext(_ATOM + "id", "")
        if "/api/errors" in entry_id:
            # arXiv reports a malformed query as an entry inside a normal feed.
            raise WebServiceError(SOURCE_ID, "bad_request")
        try:
            identifier = _paper_id(entry_id)
        except WebServiceError:
            continue
        hits.append(
            Hit(
                source_id=SOURCE_ID,
                url=f"https://arxiv.org/abs/{identifier}",
                pdf_url=f"https://arxiv.org/pdf/{identifier}",
                ref=REF_PREFIX + identifier,
                title=" ".join(entry.findtext(_ATOM + "title", "").split()),
                snippet=" ".join(entry.findtext(_ATOM + "summary", "").split())[:12000],
                authors=[
                    author.findtext(_ATOM + "name", "")
                    for author in entry.findall(_ATOM + "author")
                ],
                published=entry.findtext(_ATOM + "published") or None,
                updated=entry.findtext(_ATOM + "updated") or None,
            )
        )
    return hits


def _published_since(hit: Hit, year: int) -> bool:
    published = (hit.published or "")[:4]
    return published.isdigit() and int(published) >= year


def _read_document(raw: bytes, pages: list[int] | None, figures: bool) -> tuple[dict, list[bytes]]:
    """Parse a PDF, separating a wrong page request from a broken document."""
    from deeptutor.utils import pdf_backend

    try:
        count = pdf_backend.page_count(raw)
    except TimeoutError:
        raise
    except Exception:
        raise WebServiceError(SOURCE_ID, "unreadable") from None
    if not 1 <= count <= _PDF_READ_MAX_PAGES:
        raise WebServiceError(SOURCE_ID, "unreadable")
    if pages and max(pages) > count:
        raise WebServiceError(SOURCE_ID, "bad_request")
    try:
        return read_pdf(raw, pages, figures)
    except TimeoutError:
        raise
    except Exception:
        raise WebServiceError(SOURCE_ID, "unreadable") from None


def _store(cache_root: Path, digest: str, raw: bytes) -> None:
    """Write complete bytes under their digest; readers never see a partial PDF."""
    cache_root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache_root, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(raw)
            handle.flush()
            temporary.replace(cache_root / f"{digest}.pdf")
        except OSError:
            temporary.unlink(missing_ok=True)
            raise


def _abstract_page(paper: Hit, max_chars: int) -> Page:
    """Describe a paper by its abstract alone; ``pages`` stays None and ``partial`` is set."""
    return Page(
        source_id=SOURCE_ID,
        url=paper.url,
        title=paper.title,
        text=paper.snippet[:max_chars],
        truncated=len(paper.snippet) > max_chars,
        content_type="text/plain",
        partial=True,
        meta=paper,
    )


async def _pace(max_wait: float | None = None) -> bool:
    """Wait for the next arXiv slot; take none and return False past ``max_wait``."""
    global _NEXT_API
    with _API_LOCK:
        now = time.monotonic()
        delay = max(0, _NEXT_API - now)
        if max_wait is not None and delay > max_wait:
            return False
        _NEXT_API = max(now, _NEXT_API) + ARXIV_MIN_INTERVAL_S
    if delay:
        await asyncio.sleep(delay)
    return True


class ArxivSource:
    def __init__(
        self,
        client_factory: ClientFactory | None = None,
        cache_root: Callable[[], Path] | None = None,
        deadline: float | None = None,
    ) -> None:
        self._deadline = deadline
        self._client_factory = client_factory or research_client
        self._cache_root = cache_root or (
            lambda: get_path_service().get_parse_cache_root() / "research"
        )

    async def _feed(self, params: dict[str, str | int], max_wait: float | None = None) -> list[Hit]:
        if not await _pace(max_wait):
            raise WebServiceError(SOURCE_ID, "rate_limited")
        return _parse_feed(
            await self._download(
                _API + urlencode(params, quote_via=quote), _FEED_MAX_BYTES, "application/atom+xml"
            )
        )

    async def _download(self, url: str, limit: int, accept: str) -> bytes:
        return await download(
            SOURCE_ID,
            url,
            client_factory=self._client_factory,
            hosts=HOSTS,
            limit=limit,
            accept=accept,
        )

    async def search(self, q: SearchQuery, creds: RuntimeCredentials | None) -> list[Hit]:
        if len(q.query) > _QUERY_MAX_CHARS:
            raise WebServiceError(SOURCE_ID, "bad_request")
        limit = min(q.limit, ARXIV_MAX_RESULTS)
        by_date = q.sort == "date"
        params = {
            "search_query": q.query,
            # The API cannot filter by year, so ask for spare rows to drop.
            "max_results": min(2 * limit, _YEAR_FETCH_CAP) if q.since_year else limit,
            "sortBy": "submittedDate" if by_date else "relevance",
            "sortOrder": "descending",
        }
        budget = RESEARCH_TIMEOUT_S
        if self._deadline is not None:
            budget = min(budget, self._deadline - asyncio.get_running_loop().time())
        async with asyncio.timeout(budget):
            hits = await self._feed(params, max(0.0, budget - _REQUEST_ROOM_S))
        if q.since_year:
            hits = [hit for hit in hits if _published_since(hit, q.since_year)]
        if by_date:
            hits.sort(key=lambda hit: hit.published or "", reverse=True)
        return hits[:limit]

    async def _paper(self, identifier: str, max_wait: float | None = None) -> Hit:
        for hit in await self._feed({"id_list": identifier}, max_wait):
            returned = _paper_id(hit.ref or "")
            if identifier in {returned, _unversioned(returned)}:
                return hit
        raise WebServiceError(SOURCE_ID, "not_found")

    async def fetch(
        self, ref_or_url: str, opts: FetchQuery, creds: RuntimeCredentials | None
    ) -> Page:
        """Read a paper; for a plain URL, settle for its abstract when the PDF gives no text."""
        budget = fetch_budget(opts)
        plain = is_plain_url(opts)
        paper: Hit | None = None
        try:
            async with asyncio.timeout(budget):
                paper = await self._paper(_paper_id(ref_or_url), budget - _REQUEST_ROOM_S)
                pdf_url = paper.pdf_url or ""
                raw = await self._download(pdf_url, ARXIV_MAX_BYTES, "application/pdf")
                if not raw.startswith(b"%PDF-"):
                    raise WebServiceError(SOURCE_ID, "not_pdf")
                document, images = await asyncio.to_thread(
                    _read_document, raw, opts.pages or None, opts.figures
                )
                if plain and document["text_status"] != "extracted":
                    raise WebServiceError(SOURCE_ID, "unreadable")
        except Exception as exc:
            code = exception_error(exc)
            if not plain or paper is None or not paper.snippet or code == "disallowed_host":
                raise
            logger.info("arXiv PDF was not read, keeping the abstract: error=%s", code)
            return _abstract_page(paper, opts.max_chars)
        # Outside the budget: a slow disk must not discard a paper already read.
        digest = hashlib.sha256(raw).hexdigest()
        try:
            await asyncio.to_thread(_store, self._cache_root(), digest, raw)
        except Exception as exc:
            logger.warning("arXiv PDF cache write failed: %s", type(exc).__name__)
        pages = [
            PageText(page=row["page"], text=row["text"], truncated=row["text_truncated"])
            for row in document["pages"]
        ]
        text = "\n\n".join(page.text for page in pages)
        return Page(
            source_id=SOURCE_ID,
            url=pdf_url,
            title=paper.title,
            text=text[: opts.max_chars],
            truncated=len(text) > opts.max_chars,
            content_type="application/pdf",
            pages=pages,
            total_pages=document["total_pages"],
            partial=document["partial"],
            text_status=document["text_status"],
            images=[
                PageImage(page=number, png=png)
                for number, png in zip(document["rendered_pages"], images, strict=True)
            ]
            or None,
            sha256=digest,
            meta=paper,
        )

    def spec(self) -> SourceSpec:
        return SourceSpec(
            id=SOURCE_ID,
            kinds=frozenset({"search", "fetch"}),
            configured=lambda: True,
            limits=ARXIV_LIMITS,
            search=self.search,
            fetch=self.fetch,
            hosts=HOSTS,
        )
