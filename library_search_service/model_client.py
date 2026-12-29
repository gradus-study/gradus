"""Bounded asynchronous embedding and rerank transport with text-free failures."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import os
import random
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
import numpy as np


class ModelUnavailable(RuntimeError):
    """A provider failure identified only by a diagnostic code."""


@dataclass(frozen=True)
class ModelSettings:
    """Operator settings; model identifiers and the optional secret come only from env."""

    embed_url: str = ""
    rerank_url: str = ""
    embed_model: str = ""
    rerank_model: str = ""
    key_env: str = "LIBRARY_SEARCH_API_KEY"
    concurrency: int = 2
    queue_size: int = 64
    attempts: int = 4
    timeout: float = 15.0

    @classmethod
    def from_environment(cls) -> ModelSettings:
        prefix = "LIBRARY_SEARCH_"
        values = {
            field: os.environ.get(
                prefix + ("API_KEY_ENV" if field == "key_env" else field.upper()), default
            ).strip()
            for field, default in (
                ("embed_url", ""),
                ("rerank_url", ""),
                ("embed_model", ""),
                ("rerank_model", ""),
                ("key_env", "LIBRARY_SEARCH_API_KEY"),
            )
        }
        for name, default, low, high, parse in (
            ("concurrency", 2, 1, 32, int),
            ("queue_size", 64, 1, 4096, int),
            ("attempts", 4, 1, 10, int),
            ("timeout", 15.0, 0.1, 120, float),
        ):
            try:
                value = parse(os.environ.get(prefix + name.upper(), str(default)))
                values[name] = value if low <= value <= high else default
            except ValueError:
                values[name] = default
        return cls(**values)


def normalized(values: Any, dimensions: int = 1024) -> np.ndarray:
    """Validate embedding shape and normalize using the original float32 arithmetic."""
    matrix = np.asarray(values, dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[1] != dimensions or not np.isfinite(matrix).all():
        raise ModelUnavailable("embedding_invalid")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or np.any(norms <= 0):
        raise ModelUnavailable("embedding_invalid")
    return np.ascontiguousarray(matrix / norms)


def retry_after(response: httpx.Response) -> float:
    """Read either form of Retry-After without propagating provider messages."""
    raw = response.headers.get("Retry-After", "")
    try:
        seconds = float(raw)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return 0.0
    return max(0.0, seconds) if math.isfinite(seconds) else 0.0


class ModelClient:
    """Keep admission during retry waits and always release it on cancellation."""

    def __init__(
        self,
        config: ModelSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Any = asyncio.sleep,
        clock: Any = time.monotonic,
    ) -> None:
        self.config = config
        self.transport = transport
        self.sleep = sleep
        self.clock = clock
        self.semaphore = asyncio.Semaphore(config.concurrency)
        self.admitted = 0
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _get_client(self) -> httpx.AsyncClient:
        """Return a reusable HTTP client bound to the running event loop."""
        loop = asyncio.get_running_loop()
        old_client, old_loop = self._client, self._client_loop
        if (
            old_client is None
            or old_client.is_closed
            or old_loop is not loop
            or old_loop.is_closed()
        ):
            if old_client is not None and not old_client.is_closed and old_loop is not loop:
                if old_loop is not None and not old_loop.is_closed() and old_loop.is_running():
                    asyncio.run_coroutine_threadsafe(old_client.aclose(), old_loop)
            self._client = httpx.AsyncClient(transport=self.transport, trust_env=False)
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        """Close the reusable HTTP client if one is open on a live event loop."""
        client, client_loop = self._client, self._client_loop
        self._client = None
        self._client_loop = None
        if client is not None and not client.is_closed:
            if client_loop is None or not client_loop.is_closed():
                await client.aclose()

    def endpoint(self, kind: str) -> str:
        value = getattr(self.config, kind + "_url")
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ModelUnavailable(kind + "_url_invalid")
        return value

    def check_available(self, kind: str | None = None) -> None:
        """Validate one operation's endpoint, or both for overall readiness."""
        if kind is None:
            self.endpoint("embed")
            self.endpoint("rerank")
        else:
            self.endpoint(kind)

    async def post(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Post with bounded retries for transport errors, 429 and server failures."""
        key = os.environ.get(self.config.key_env, "").strip() if self.config.key_env else ""
        if self.config.key_env and not key:
            raise ModelUnavailable("hybrid_key_absent")
        if self.admitted >= self.config.concurrency + self.config.queue_size:
            raise ModelUnavailable("hybrid_queue_full")
        self.admitted += 1
        try:
            deadline = self.clock() + self.config.timeout
            # Waiting for a slot counts against the same budget as the request and its retries.
            try:
                await asyncio.wait_for(
                    self.semaphore.acquire(), timeout=max(0.0, deadline - self.clock())
                )
            except TimeoutError:
                raise ModelUnavailable("hybrid_queue_full") from None
            try:
                client = self._get_client()
                for attempt in range(self.config.attempts):
                    try:
                        remaining = deadline - self.clock()
                        if remaining <= 0:
                            raise httpx.TimeoutException("request deadline exceeded")
                        # httpx limits each read, not the whole call: a trickling reply must not outlive the budget.
                        try:
                            response = await asyncio.wait_for(
                                client.post(
                                    url,
                                    json=payload,
                                    headers={"Authorization": f"Bearer {key}"} if key else {},
                                    timeout=remaining,
                                ),
                                timeout=remaining,
                            )
                        except TimeoutError:
                            raise httpx.TimeoutException("request deadline exceeded") from None
                        response.raise_for_status()
                    except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                        retryable = isinstance(exc, httpx.TransportError) or (
                            exc.response.status_code == 429 or exc.response.status_code >= 500
                        )
                        if not retryable or attempt + 1 == self.config.attempts:
                            raise
                        minimum = (
                            retry_after(exc.response)
                            if isinstance(exc, httpx.HTTPStatusError)
                            else 0
                        )
                        remaining = deadline - self.clock()
                        if remaining <= 0:
                            raise httpx.TimeoutException("request deadline exceeded")
                        delay = minimum + random.uniform(0, min(8, 0.5 * 2**attempt))
                        await self.sleep(min(delay, remaining))
                    else:
                        result = response.json()
                        if not isinstance(result, dict):
                            raise ValueError
                        return result
            finally:
                self.semaphore.release()
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise ModelUnavailable("hybrid_request_failed") from None
        finally:
            self.admitted -= 1

    async def embed(self, texts: list[str]) -> np.ndarray:
        result = await self.post(
            self.endpoint("embed"), {"model": self.config.embed_model, "input": texts}
        )
        try:
            rows = sorted(result["data"], key=lambda row: row["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise ValueError
            return normalized([row["embedding"] for row in rows])
        except (KeyError, ValueError, TypeError, OverflowError):
            raise ModelUnavailable("embedding_invalid") from None

    async def rerank(self, query: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not rows:
            return []
        result = await self.post(
            self.endpoint("rerank"),
            {
                "model": self.config.rerank_model,
                "query": query,
                "documents": [str(row.get("content") or "") for row in rows],
                "top_n": len(rows),
                "return_documents": False,
            },
        )
        try:
            results = result["results"]
            indices = [row["index"] for row in results]
            if any(type(index) is not int for index in indices) or sorted(indices) != list(
                range(len(rows))
            ):
                raise ValueError
            ranked = []
            for hit in results:
                raw = hit["relevance_score"]
                score = float(raw)
                if isinstance(raw, bool) or not math.isfinite(score) or not 0 <= score <= 1:
                    raise ValueError
                ranked.append(dict(rows[hit["index"]], score=score))
            return sorted(ranked, key=lambda row: -row["score"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ModelUnavailable("rerank_invalid") from None
