# Modified by the Gradus project, 2026.
"""Fetch readable page content through Jina Reader for the web service's ``web`` source."""

from __future__ import annotations

import asyncio
import codecs
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import ipaddress
import logging
import os
import random
import re
import socket
import time
from typing import Any
from urllib.parse import quote, unquote, urlparse

import httpx

from deeptutor.gradus_version import USER_AGENT

logger = logging.getLogger(__name__)

DEFAULT_MAX_CHARS = 50_000
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_S = 15.0
ALLOWED_SCHEMES = {"http", "https"}
_JINA_TITLE_RE = re.compile(r"(?m)^Title:\s*(.+?)\s*$")


@dataclass(frozen=True)
class FetchOutcome:
    """Outcome returned to the model, with source URL retained for citations."""

    ok: bool
    markdown: str = ""
    url: str = ""
    title: str = ""
    truncated: bool = False
    error: str = ""


class ResponseTooLargeError(ValueError):
    """The reader's response exceeded ``MAX_RESPONSE_BYTES``."""


class PageReader:
    """Interface for retrieving readable Markdown for a validated page URL."""

    async def read(self, url: str, client: Any, **options: Any) -> Any:
        raise NotImplementedError


class JinaReader(PageReader):
    """Jina Reader adapter with keyless-first rate-limit recovery."""

    async def read(
        self,
        url: str,
        client: Any,
        *,
        timeout_s: float,
        sleep: Any = asyncio.sleep,
        clock: Any = time.monotonic,
        jitter: Any = random.uniform,
        api_key: str | None = None,
    ) -> tuple[str, Any, bool]:
        endpoint = "https://r.jina.ai/" + quote(url, safe=":/?&=%+@")
        request_url = httpx.URL(endpoint)
        endpoint_prefix = "https://r.jina.ai/"
        if not str(request_url).startswith(endpoint_prefix) or str(request_url)[
            len(endpoint_prefix) :
        ] != quote(url, safe=":/?&=%+@"):
            raise ValueError("Invalid Jina Reader URL.")
        headers = {"X-Retain-Images": "none", "X-Retain-Links": "none"}
        started = clock()
        backoff_total = 0.0
        rate_limits = 0
        retries = 0
        used_key = False
        response = await _jina_request(client, endpoint, headers, timeout_s)
        rate_limits += response.status_code == 429
        while response.status_code == 429 and retries < 3:
            retries += 1
            retry_after = response.headers.get("Retry-After")
            delay = _retry_delay(retry_after, 2**retries)
            if delay > 0:
                delay += jitter(0.0, min(0.25, delay * 0.1))
            elapsed = clock() - started
            remaining = max(0.0, timeout_s - elapsed)
            # Keep a portion of the timeout for the single credentialed retry.
            key_budget = min(1.0, timeout_s / 4) if api_key else 0.0
            wait_budget = max(0.0, remaining - key_budget)
            if delay > wait_budget:
                break
            if delay <= 0 and retries > 1:
                break
            await sleep(delay)
            backoff_total += delay
            request_budget = max(0.0, timeout_s - (clock() - started))
            if request_budget <= 0:
                break
            response = await _jina_request(client, endpoint, headers, request_budget)
            rate_limits += response.status_code == 429
        if response.status_code == 429 and api_key and timeout_s - (clock() - started) > 0:
            used_key = True
            response = await _jina_request(
                client,
                endpoint,
                {**headers, "Authorization": f"Bearer {api_key}"},
                timeout_s - (clock() - started),
            )
            rate_limits += response.status_code == 429
        logger.info(
            "web_fetch jina used_key=%s usage_tokens=%s rate_limits=%d backoff_seconds=%.3f status=%d",
            used_key,
            response.headers.get("x-usage-tokens", ""),
            rate_limits,
            backoff_total,
            response.status_code,
        )
        body = getattr(response, "_web_fetch_body", "")
        return body, response, used_key


async def _jina_request(client: Any, endpoint: str, headers: dict, timeout: float) -> Any:
    # httpx's timeout bounds each read, not the whole body; a slow trickle could otherwise
    # outlast the fetch budget, so the full request and read share one deadline.
    async with asyncio.timeout(timeout):
        async with client.stream("GET", endpoint, headers=headers, timeout=timeout) as response:
            response._web_fetch_body = (
                await _bounded_read(response, MAX_RESPONSE_BYTES)
                if (200 <= response.status_code < 300)
                else ""
            )
            return response


def _retry_delay(value: str | None, fallback: float) -> float:
    if value:
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                target = parsedate_to_datetime(value)
                if target.tzinfo is None:
                    target = target.replace(tzinfo=timezone.utc)
                return max(0.0, (target - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return fallback


async def fetch_url_as_markdown(
    url: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    user_agent: str = USER_AGENT,
    client_factory: Any = None,
    host_validator: Any = None,
    page_reader: PageReader | None = None,
    sleep: Any = asyncio.sleep,
    clock: Any = time.monotonic,
    jitter: Any = random.uniform,
) -> FetchOutcome:
    """Validate a URL, read it through Jina, and return capped Markdown."""
    clean_url = (url or "").strip().strip("`\"'")
    parsed = urlparse(clean_url)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        return FetchOutcome(
            False,
            error=f"Unsupported URL scheme: {parsed.scheme or '(empty)'}. Use http:// or https://.",
        )
    host = (parsed.hostname or "").strip()
    if not host:
        return FetchOutcome(False, error="URL is missing a host.")
    if parsed.username is not None or parsed.password is not None:
        return FetchOutcome(False, error="URLs containing user information are not allowed.")
    if any(segment in {".", ".."} for segment in unquote(parsed.path).split("/")):
        return FetchOutcome(False, error="URL path cannot contain dot segments.")
    citation_url = clean_url
    try:
        ascii_host = host.encode("idna").decode("ascii")
        port = f":{parsed.port}" if parsed.port is not None else ""
    except (UnicodeError, ValueError):
        return FetchOutcome(False, error="URL contains an invalid host or port.")
    parsed = parsed._replace(netloc=ascii_host + port)
    clean_url = parsed.geturl()
    validator = host_validator or _is_disallowed_host
    if validator(ascii_host):
        return FetchOutcome(False, error=f"Refusing to fetch private/loopback host: {host}.")
    factory = client_factory or _default_client_factory
    reader = page_reader or JinaReader()
    try:
        async with factory(timeout=timeout_s, user_agent=user_agent) as client:
            text, response, _ = await reader.read(
                clean_url,
                client,
                timeout_s=timeout_s,
                sleep=sleep,
                clock=clock,
                jitter=jitter,
                api_key=os.environ.get("JINA_API_KEY", "").strip() or None,
            )
    except TimeoutError:
        return FetchOutcome(False, error=f"Fetch timed out after {timeout_s:g} s.")
    except httpx.HTTPError as exc:
        return FetchOutcome(
            False, error=f"Network error ({type(exc).__name__}): {str(exc) or type(exc).__name__}"
        )
    except Exception as exc:
        return FetchOutcome(False, error=f"Unexpected fetch failure: {exc}")
    status = response.status_code
    if status == 429:
        return FetchOutcome(
            False, url=citation_url, error="Jina Reader rate limit exceeded (HTTP 429)."
        )
    if not 200 <= status < 300:
        return FetchOutcome(
            False, url=citation_url, error=f"HTTP {status} from Jina Reader for {citation_url}."
        )
    title_match = _JINA_TITLE_RE.search(text)
    title = title_match.group(1).strip() if title_match else ""
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars].rstrip() + "\n…[truncated]"
    return FetchOutcome(True, markdown=text, url=citation_url, title=title, truncated=truncated)


def _default_client_factory(*, timeout: float, user_agent: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, headers={"User-Agent": user_agent})


def _is_disallowed_host(host: str) -> bool:
    """Fail closed for private, loopback, link-local, or unresolved hosts."""
    candidate = host.strip("[]")
    try:
        return _is_disallowed_ip(ipaddress.ip_address(candidate))
    except ValueError:
        pass
    if candidate.lower() in {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
    } or candidate.lower().endswith(".local"):
        return True
    try:
        infos = socket.getaddrinfo(candidate, None)
    except OSError:
        return True
    if not infos:
        return True
    try:
        return any(_is_disallowed_ip(ipaddress.ip_address(info[4][0])) for info in infos)
    except (IndexError, TypeError, ValueError):
        return True


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def _bounded_read(response: httpx.Response, limit: int) -> str:
    """Bound response memory for the Jina Reader response."""
    length = response.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit:
        raise ResponseTooLargeError("Jina Reader response exceeds the size limit.")
    buf = bytearray()
    async for chunk in response.aiter_bytes():
        if len(buf) + len(chunk) > limit:
            raise ResponseTooLargeError("Jina Reader response exceeds the size limit.")
        buf.extend(chunk)
    content_type = response.headers.get("content-type", "")
    charset = re.search(r"charset\s*=\s*['\"]?([\w.:-]+)", content_type, re.IGNORECASE)
    encoding = charset.group(1) if charset else "utf-8"
    if buf.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    try:
        codecs.lookup(encoding)
    except LookupError:
        encoding = "utf-8"
    return buf.decode(encoding, errors="replace")


__all__ = [
    "DEFAULT_MAX_CHARS",
    "FetchOutcome",
    "JinaReader",
    "PageReader",
    "ResponseTooLargeError",
    "fetch_url_as_markdown",
]
