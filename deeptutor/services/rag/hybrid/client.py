"""A bounded embedding/rerank request queue shared by KB requests on an event loop."""

import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import os
from typing import Any
import weakref

import httpx
import numpy as np
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_random_exponential

from .config import HybridConfig, endpoint_url


class HybridUnavailable(RuntimeError):
    """A text-free diagnostic code; never wrap provider exception messages."""


def normalized(values: Any, dimensions: int | None = None) -> np.ndarray:
    matrix = np.asarray(values, dtype=np.float32)
    if (
        matrix.ndim != 2
        or not matrix.shape[1]
        or (dimensions is not None and matrix.shape[1] != dimensions)
        or not np.isfinite(matrix).all()
    ):
        raise HybridUnavailable("embedding_invalid")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or np.any(norms <= 0):
        raise HybridUnavailable("embedding_invalid")
    return np.ascontiguousarray(matrix / norms)


def retryable(exc: BaseException) -> bool:
    return isinstance(exc, httpx.TransportError) or (
        isinstance(exc, httpx.HTTPStatusError)
        and (exc.response.status_code == 429 or exc.response.status_code >= 500)
    )


def retry_after(response: httpx.Response) -> float:
    raw = response.headers.get("Retry-After", "")
    try:
        seconds = float(raw)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return 0.0
    return max(0.0, seconds) if math.isfinite(seconds) else 0.0


class SiliconFlow:
    """Queue slots include retry waits; cancellation always releases admission."""

    def __init__(
        self,
        config: HybridConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Any = asyncio.sleep,
    ) -> None:
        self.config = config
        self.transport = transport
        self.sleep = sleep
        self.semaphore = asyncio.Semaphore(config.concurrency)
        self.admitted = 0

    def endpoint(self, kind: str, url: str | None = None) -> str:
        value = getattr(self.config, kind + "_url") if url is None else url
        if not value:
            raise HybridUnavailable(kind + "_url_absent")
        try:
            return endpoint_url(value)
        except ValueError:
            raise HybridUnavailable(kind + "_url_invalid") from None

    def check_available(self) -> None:
        self.endpoint("embed")
        self.endpoint("rerank")

    async def post(
        self, url: str, payload: dict[str, Any], *, key_env: str | None = None
    ) -> dict[str, Any]:
        key_env = self.config.key_env if key_env is None else key_env
        key = os.environ.get(key_env, "").strip() if key_env else ""
        if key_env and not key:
            raise HybridUnavailable("hybrid_key_absent")
        if self.admitted >= self.config.concurrency + self.config.queue_size:
            raise HybridUnavailable("hybrid_queue_full")
        self.admitted += 1
        try:
            async with self.semaphore:
                jitter = wait_random_exponential(multiplier=0.5, max=8)

                def wait(state: Any) -> float:
                    exc = state.outcome.exception()
                    minimum = (
                        retry_after(exc.response) if isinstance(exc, httpx.HTTPStatusError) else 0
                    )
                    return minimum + jitter(state)

                async with httpx.AsyncClient(
                    transport=self.transport, timeout=self.config.timeout, trust_env=False
                ) as client:
                    async for attempt in AsyncRetrying(
                        retry=retry_if_exception(retryable),
                        stop=stop_after_attempt(self.config.attempts),
                        wait=wait,
                        sleep=self.sleep,
                        reraise=True,
                    ):
                        with attempt:
                            response = await client.post(
                                url,
                                json=payload,
                                headers={"Authorization": f"Bearer {key}"} if key else {},
                            )
                            response.raise_for_status()
                            value = response.json()
                            if not isinstance(value, dict):
                                raise ValueError
                            return value
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HybridUnavailable("hybrid_request_failed") from None
        finally:
            self.admitted -= 1
        raise HybridUnavailable("hybrid_request_failed")

    async def embed(
        self,
        texts: list[str],
        *,
        url: str | None = None,
        key_env: str | None = None,
        model: str | None = None,
    ) -> np.ndarray:
        result = await self.post(
            self.endpoint("embed", url),
            {"model": model or self.config.embed_model, "input": texts},
            key_env=key_env,
        )
        try:
            rows = sorted(result["data"], key=lambda row: row["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise ValueError
            return normalized([row["embedding"] for row in rows], dimensions=1024)
        except (KeyError, ValueError, TypeError):
            raise HybridUnavailable("embedding_invalid") from None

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
            raise HybridUnavailable("rerank_invalid") from None


_CLIENTS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def shared_client() -> SiliconFlow:
    loop = asyncio.get_running_loop()
    config = HybridConfig.from_env()
    cached = _CLIENTS.get(loop)
    if cached is None or cached.config != config:
        cached = SiliconFlow(config)
        _CLIENTS[loop] = cached
    return cached
