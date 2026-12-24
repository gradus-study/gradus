"""The default search: Exa, then Tavily.

A provider without its key is left out. One that fails, takes too long or has used
its free quota makes room for the next. When none answers, that is an error, never an
empty result. The order and the credentials come from
``provider_runtime.default_search_chain``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable
import logging
import queue
import threading
import time
from typing import Any

import requests
from urllib3.exceptions import NewConnectionError

from deeptutor.services.config import SearchChainStep, default_search_chain

from .. import quota
from ..base import BaseSearchProvider
from ..types import WebSearchResponse
from . import register_provider
from .exa import ExaProvider
from .tavily import TavilyProvider

logger = logging.getLogger(__name__)

#: Two to three times the median measured in production (1.3 s and 2.6 s). Together 10 s: with the
#: judge's 10 s, a second query still fits into the 30 s that the evidence search has for the web.
STEP_SECONDS = {"exa": 4.0, "tavily": 6.0}
#: With less time left, another provider is not started.
MIN_STEP_SECONDS = 0.5
_PROVIDERS: dict[str, type[BaseSearchProvider]] = {
    "exa": ExaProvider,
    "tavily": TavilyProvider,
}


class SearchChainError(Exception):
    """No provider of the default chain answered. Names causes, never the query or a key."""


def _status(error: BaseException) -> int | None:
    code = getattr(error, "status_code", None)
    if code is None:
        code = getattr(getattr(error, "response", None), "status_code", None)
    return code if isinstance(code, int) else None


def _cause(error: BaseException) -> str:
    status = _status(error)
    return f"HTTP {status}" if status else type(error).__name__


def _never_sent(error: Exception) -> bool:
    """Whether it is certain that the request did not reach the provider."""
    if isinstance(
        error,
        (requests.ConnectTimeout, requests.exceptions.ProxyError, requests.exceptions.InvalidURL),
    ):
        return True
    # A refused connection or an unknown host: requests wraps the reason twice.
    reason = getattr(error.args[0], "reason", None) if error.args else None
    return isinstance(reason, NewConnectionError)


def _in_time(name: str, call: Callable[[], WebSearchResponse], seconds: float) -> WebSearchResponse:
    """Run one search for at most ``seconds``, address lookup and slow bodies included.

    The timeout of ``requests`` covers one network wait only. The use is counted in the same
    thread after the answer is handed over: a slow disk costs the student no time, and a search
    that was given up is still counted.
    """
    outcome: queue.SimpleQueue[WebSearchResponse | Exception] = queue.SimpleQueue()

    def run() -> None:
        try:
            response = call()
        except Exception as exc:
            outcome.put(exc)
            if not _never_sent(exc):  # perhaps charged
                quota.record(name, None)
            return
        outcome.put(response)
        quota.record(name, response.usage.get("cost"))

    threading.Thread(target=run, name="web-search", daemon=True).start()
    try:
        result = outcome.get(timeout=seconds)
    except queue.Empty:
        raise TimeoutError from None
    if isinstance(result, Exception):
        raise result
    return result


@register_provider("auto")
class AutoSearchProvider(BaseSearchProvider):
    """Exa and Tavily in turn."""

    description = "Exa, then Tavily"

    def _get_api_key(self) -> str:
        return ""  # the keys belong to the steps

    def _search_step(
        self, step: SearchChainStep, query: str, max_results: int, seconds: float
    ) -> WebSearchResponse:
        provider = _PROVIDERS[step.provider](api_key=step.api_key, proxy=self.proxy)
        options: dict[str, Any] = {"max_results": max_results, "timeout": seconds}
        if step.provider == "tavily":
            options.update(include_answer=False, include_usage=True)

        def call() -> WebSearchResponse:
            return provider.search(query, **options)

        return _in_time(step.provider, call, seconds)

    def search(
        self, query: str, max_results: int = 5, time_limit: float | None = None, **kwargs: Any
    ) -> WebSearchResponse:
        """Return the first answer; ``time_limit`` is in seconds for the whole chain."""
        total = sum(STEP_SECONDS.values()) if time_limit is None else time_limit
        until = time.monotonic() + total
        skipped: list[str] = []
        for step in default_search_chain():
            name = step.provider
            if quota.PAUSES.active(name):
                skipped.append(f"{name}: paused")
                continue
            if quota.used_up(name):
                skipped.append(f"{name}: monthly quota used")
                continue
            seconds = min(STEP_SECONDS[name], until - time.monotonic())
            if seconds < MIN_STEP_SECONDS:
                skipped.append(f"{name}: no time left")
                break
            started = time.monotonic()
            try:
                response = self._search_step(step, query, max_results, seconds)
            except Exception as exc:
                cause = _cause(exc)
                skipped.append(f"{name}: {cause}")
                logger.warning("search_step_failed provider=%s cause=%s", name, cause)
                # A short remainder says nothing about the provider.
                if _status(exc) or seconds == STEP_SECONDS[name]:
                    quota.PAUSES.failed(name, _status(exc))
                continue
            quota.PAUSES.answered(name)
            logger.info(
                "search_step_answered provider=%s results=%d seconds=%.2f",
                name,
                len(response.search_results),
                time.monotonic() - started,
            )
            response.metadata["search_chain"] = {"used": name, "skipped": skipped}
            return response
        raise SearchChainError("; ".join(skipped) or "no search provider is set up")


def chain_status() -> dict[str, Any]:
    """The default chain for the settings page. Reads a file: call it off the event loop."""
    usage = quota.MonthlyUsage(quota.usage_file())
    set_up = {step.provider for step in default_search_chain()}
    rows = []
    for name, limits in quota.QUOTAS.items():
        requests_made, used = usage.this_month(name)
        limit = limits.limit()
        if name not in set_up:
            state = "not_set_up"
        elif used >= limit:
            state = "quota_used"
        else:
            state = "paused" if quota.PAUSES.active(name) else "ready"
        rows.append(
            {
                "provider": name,
                "state": state,
                "requests": requests_made,
                "used": used,
                "limit": limit,
                "unit": limits.unit,
            }
        )
    return {"month": quota.current_month(), "providers": rows}


__all__ = ["AutoSearchProvider", "STEP_SECONDS", "SearchChainError", "chain_status"]
