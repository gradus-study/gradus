# Modified by the Gradus project, 2026.
"""Read one page through the web service for the tools that show pages to the model."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from deeptutor.services.search.web_service import (
    FETCH_DEFAULT_MAX_CHARS,
    ErrorCode,
    FetchQuery,
    Page,
    WebServiceError,
)
from deeptutor.services.search.web_service_impl import WebServiceFacade, has_main_content

DEFAULT_MAX_CHARS = FETCH_DEFAULT_MAX_CHARS
_TRUNCATED = "\n…[truncated]"
_NO_README = "[This repository's README could not be read; only the files below were.]"
_ABSTRACT_ONLY = "[Only the abstract could be read, not the full text.]"


@dataclass(frozen=True)
class PageOutcome:
    """A page as the model sees it, or the reason it could not be read."""

    ok: bool
    markdown: str = ""
    url: str = ""
    title: str = ""
    truncated: bool = False
    error: str = ""


def _error_text(code: ErrorCode | None, url: str) -> str:
    if code == "bad_request":
        return (
            "This URL cannot be read. Use a full http:// or https:// address with a valid host "
            "and port, no user information, and no dot segments in the path."
        )
    if code == "disallowed_host":
        return f"Refusing to fetch private/loopback host: {urlsplit(url).hostname}."
    if code == "timeout":
        return f"Fetch timed out for {url}."
    if code == "rate_limited":
        return f"Rate limit exceeded (HTTP 429) for {url}."
    if code == "not_found":
        return f"HTTP 404 for {url}."
    if code == "invalid_credentials":
        return f"Access refused for {url}."
    if code == "too_large":
        return "The response exceeds the size limit."
    if code in {"not_pdf", "unreadable"}:
        return f"No readable PDF was found at {url}."
    return f"Network or upstream error for {url}."


def _repository_text(page: Page) -> str:
    """Join the files that were read; the rest get one closing line, not one each."""
    files = page.files or []
    read = [row for row in files if row.status == "read"]
    parts = [f"## {row.path}\n\n{row.text}{_TRUNCATED if row.truncated else ''}" for row in read]
    if not has_main_content(page):
        parts.insert(0, _NO_README)
    if len(read) < len(files):
        parts.append("[Some other files of this repository could not be read.]")
    return "\n\n".join(parts)


async def fetch_page(url: str, *, max_chars: int = DEFAULT_MAX_CHARS) -> PageOutcome:
    """Fetch a URL through the web service; failures come back as readable text."""
    url = url.strip().strip("`\"'")
    if not url:
        return PageOutcome(False, error=_error_text("bad_request", url))
    max_chars = max(1, max_chars)
    try:
        page = await WebServiceFacade().fetch(FetchQuery(url=url, max_chars=max_chars))
    except WebServiceError as exc:
        status = exc.source_status
        if status.error_code == "disallowed_host" and status.source_id != "web":
            # GitHub and arXiv addresses are public; what was refused is a redirect target.
            error = f"{url} redirects to a host that is not allowed."
        else:
            error = _error_text(status.error_code, url)
        return PageOutcome(False, url=url, error=error)
    if page.source_id == "web":  # the page reader marks its own cut
        text, truncated = page.text, page.truncated
    else:
        if page.files is not None:
            text = _repository_text(page)
        elif page.pages is None:
            text = f"{_ABSTRACT_ONLY}\n\n{page.text}"
        else:
            text = page.text
        cut = page.truncated or len(text) > max_chars
        truncated = cut or bool(page.partial)
        if cut or (page.partial and page.pages):
            text = text[:max_chars].rstrip() + _TRUNCATED
    return PageOutcome(True, markdown=text, url=url, title=page.title, truncated=truncated)
