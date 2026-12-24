"""Failure classification and bounded downloads shared by the web sources.

Codes come from HTTP statuses, headers and exception types, never from message
text: provider wording changes and may carry the caller's credentials.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
import re
import socket
from typing import Any
from urllib.parse import SplitResult, urljoin, urlsplit

import httpx
from pydantic import SecretStr
import requests

from deeptutor.services.mcp.network import validate_mcp_url_async

from ..web_service import (
    RESEARCH_TIMEOUT_S,
    WEB_TIMEOUT_S,
    ErrorCode,
    FetchQuery,
    WebServiceError,
)

ClientFactory = Callable[[], AbstractAsyncContextManager[httpx.AsyncClient]]
StatusClassifier = Callable[[int, Mapping[str, str]], ErrorCode]

_MAX_REQUESTS = 4  # one request plus three redirects
_HEADER_VALUE = re.compile(r"[\x21-\x7e]+")


def is_plain_url(query: FetchQuery) -> bool:
    """Whether the caller only gave a web address, so its web page is an equal answer."""
    return bool(query.url) and not (query.files or query.revision or query.pages or query.figures)


def fetch_budget(query: FetchQuery) -> float:
    """Seconds a special source may use; a plain URL keeps some for its web page."""
    return RESEARCH_TIMEOUT_S - (WEB_TIMEOUT_S if is_plain_url(query) else 0)


def status_code_error(status: int, _headers: Mapping[str, str] | None = None) -> ErrorCode:
    """Map a non-success status that means the same thing at every source."""
    if status == 401:
        return "invalid_credentials"
    if status == 404:
        return "not_found"
    if status == 429:
        return "rate_limited"
    return "upstream_error"


def exception_error(exc: BaseException) -> ErrorCode:
    """Map an exception by type or attached status, following explicit causes."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, WebServiceError):
            return current.source_status.error_code or "upstream_error"
        if isinstance(current, (TimeoutError, httpx.TimeoutException, requests.Timeout)):
            return "timeout"
        status = getattr(current, "status_code", None)
        if status is None:
            status = getattr(getattr(current, "response", None), "status_code", None)
        if isinstance(status, int):
            return status_code_error(status)
        current = current.__cause__
    return "upstream_error"


def header_secret(source_id: str, secret: SecretStr) -> str:
    """Return a key that is safe in a header.

    HTTP libraries quote an illegal header value in their exception, so a key
    with a stray newline has to be refused before a request is built.
    """
    value = secret.get_secret_value().strip()
    if not _HEADER_VALUE.fullmatch(value):
        raise WebServiceError(source_id, "invalid_credentials")
    return value


def text_field(value: Any) -> str:
    """Read an optional provider string; null and non-text values become empty."""
    return value.strip() if isinstance(value, str) else ""


def split_web_url(url: str) -> SplitResult | None:
    """Parse a plain http(s) URL on its default port, or return None."""
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443 if parsed.scheme == "https" else 80}
    ):
        return None
    return parsed


async def _check_host(source_id: str, url: str, hosts: frozenset[str]) -> str:
    parsed = split_web_url(url)
    if parsed is None or parsed.scheme != "https" or parsed.hostname not in hosts:
        raise WebServiceError(source_id, "disallowed_host")
    allowed, _detail = await validate_mcp_url_async(url, strict=True)
    if not allowed:
        # The host is already on the list, so a failed lookup is an outage;
        # only a private or metadata address is a policy violation.
        try:
            await asyncio.to_thread(socket.getaddrinfo, parsed.hostname, None)
        except OSError:
            raise WebServiceError(source_id, "upstream_error") from None
        raise WebServiceError(source_id, "disallowed_host")
    return parsed.hostname


async def download(
    source_id: str,
    url: str,
    *,
    client_factory: ClientFactory,
    hosts: frozenset[str],
    limit: int,
    accept: str,
    host_headers: Mapping[str, Mapping[str, str]] | None = None,
    classify: StatusClassifier = status_code_error,
) -> bytes:
    """Read one resource within its byte and time budgets.

    Redirects are followed by hand so that every hop is checked against
    ``hosts``; ``host_headers`` are sent to the named host only. The time budget
    here covers one resource; a fetch of several also holds its own deadline.
    """
    async with asyncio.timeout(RESEARCH_TIMEOUT_S), client_factory() as client:
        for _ in range(_MAX_REQUESTS):
            host = await _check_host(source_id, url, hosts)
            headers = {
                "User-Agent": "Gradus-Web/1",
                "Accept": accept,
                **(host_headers or {}).get(host, {}),
            }
            async with client.stream(
                "GET", url, headers=headers, follow_redirects=False
            ) as response:
                if response.is_redirect:
                    try:
                        url = urljoin(url, response.headers.get("location", ""))
                    except ValueError:
                        raise WebServiceError(source_id, "upstream_error") from None
                    continue
                if response.status_code != 200:
                    raise WebServiceError(
                        source_id, classify(response.status_code, response.headers)
                    )
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > limit:
                        raise WebServiceError(source_id, "too_large")
                    data.extend(chunk)
                return bytes(data)
    raise WebServiceError(source_id, "upstream_error")


def research_client() -> httpx.AsyncClient:
    """Create the client shared by arXiv and GitHub (30 s per phase, 10 s connect)."""
    return httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), follow_redirects=False)
