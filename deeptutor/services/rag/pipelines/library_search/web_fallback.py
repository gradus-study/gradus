"""Web search for the evidence, over the default search chain, with JEV web judgments."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import os
import re
import time
from typing import Any
from urllib.parse import urlsplit

from deeptutor.services.jev.client import JevClient, JevTransportError
from deeptutor.services.jev.cooldown import shared_cooldown
from deeptutor.services.jev_thresholds import JevThresholds

from .config import LibrarySearchConfig
from .final_sources import content_hash
from .intent import RetrievalIntent
from .judge import (
    JudgeNotConfigured,
    JudgeUnavailable,
)
from .language import QueryText
from .prompt_pack import LibrarySearchPrompts

_CONFIDENCE_THRESHOLD = JevThresholds.TREE_CONFIDENCE_PROBABILITY
_WEB_RESULT_LIMIT = 10
_WEB_SOURCE_LIMIT = 5
#: Kept from the search for the judge, which usually answers in one to two seconds.
_JUDGE_SECONDS = 3.0


def _page_key(url: str) -> str:
    """The same for one page whatever its scheme, default port, final slash or place in the page.

    A fragment that starts with ``/`` or ``!`` selects the page itself on some sites, so it counts.
    """
    parts = urlsplit(url)
    host = re.sub(r":(80|443)?$", "", parts.netloc.rpartition("@")[2].casefold())
    route = f"#{parts.fragment}" if parts.fragment.startswith(("/", "!")) else ""
    page = f"{host}{parts.path.rstrip('/')}?{parts.query}{route}"
    return hashlib.sha256(page.encode("utf-8", "replace")).hexdigest()[:12]


def web_chunk_id(url: str, summary: str) -> str:
    """``web-<page>-<text>``: the same page keeps the first part in every search.

    The second part recognizes the same text at another address; a page without a summary has none.
    """
    text = f"-{content_hash(summary)[:12]}" if summary else ""
    return f"web-{_page_key(url)}{text}"


class _HeldPages:
    """The web pages and texts behind the chunk ids that the caller already holds."""

    def __init__(self, chunk_ids: Sequence[str]) -> None:
        parts = [value.split("-")[1:] for value in chunk_ids if value.startswith("web-")]
        self.pages = {value[0] for value in parts}
        self.texts = {value[1] for value in parts if len(value) > 1}

    def __contains__(self, row: Mapping[str, Any]) -> bool:
        page, *text = web_chunk_id(row["url"], row["summary"]).split("-")[1:]
        return page in self.pages or not self.texts.isdisjoint(text)


@dataclass(frozen=True, slots=True)
class WebResult:
    status: str
    reason: str
    sources: list[dict[str, Any]] = field(default_factory=list)
    jev_requests: int = 0
    search_calls: int = 0
    seconds: float = 0.0
    input_tokens: int = 0
    cost: float | None = 0.0
    queries: list[str] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    retry_failed: bool = False
    #: Results left out because the caller already holds them.
    held: int = 0


class FallbackJevClient:
    """One-request relevance and credibility judgments for web items."""

    def __init__(self, config: LibrarySearchConfig) -> None:
        self.config = config
        self.requests_issued = 0
        self.input_tokens = 0
        self.cost: float | None = 0.0

    def reset_usage(self) -> None:
        self.requests_issued = 0
        self.input_tokens = 0
        self.cost = 0.0

    def mark_missing_usage(self) -> None:
        self.cost = None

    def _record_usage(self, payload: Mapping[str, Any]) -> None:
        usage = payload.get("usage")
        if not isinstance(usage, Mapping):
            self.cost = None
            return
        raw_tokens = usage.get("input_tokens")
        if isinstance(raw_tokens, (int, float)) and not isinstance(raw_tokens, bool):
            self.input_tokens += max(0, int(raw_tokens))
        raw_cost = usage.get("cost")
        if not isinstance(raw_cost, (int, float)) or isinstance(raw_cost, bool):
            self.cost = None
            return
        value = float(raw_cost)
        if not math.isfinite(value) or value < 0:
            self.cost = None
            return
        if self.cost is not None:
            self.cost += value

    def is_configured(self) -> bool:
        return self.config.is_configured()

    @staticmethod
    def _hostname(value: Any) -> str:
        try:
            parsed = urlsplit(str(value or ""))
            hostname = parsed.hostname
        except (TypeError, ValueError):
            return ""
        return str(hostname or "")

    @staticmethod
    def _normalize(value: str) -> str:
        return " ".join(str(value or "").split())

    @classmethod
    def _state(
        cls,
        query: str,
        intent: RetrievalIntent | None,
        candidates: Sequence[str],
    ) -> str:
        header = LibrarySearchPrompts.candidate_header()
        lines = [LibrarySearchPrompts.render(header["goal"], query=cls._normalize(query)[:800])]
        if intent is not None:
            lines.extend(
                [
                    LibrarySearchPrompts.render(
                        header["intent"],
                        intent=cls._normalize(intent.intent_text or intent.intent_id),
                    ),
                    LibrarySearchPrompts.render(
                        header["types"],
                        types="、".join(intent.required_types)
                        if intent.required_types
                        else header["no_types"],
                    ),
                ]
            )
        lines.extend(
            [
                "",
                LibrarySearchPrompts.render(header["candidates_header"], label="候选"),
            ]
        )
        prompts = LibrarySearchPrompts.section("web_fallback")
        for index, candidate in enumerate(candidates, 1):
            lines.append(
                LibrarySearchPrompts.render(
                    prompts["candidate"],
                    index=index,
                    text=cls._normalize(candidate)[:260],
                )
            )
        return "\n".join(lines)[: LibrarySearchPrompts.state_budget(4000)]

    async def judge_web(
        self,
        *,
        query: str,
        intent: RetrievalIntent | None,
        items: Sequence[Mapping[str, Any]],
        timeout_seconds: float,
    ) -> tuple[list[tuple[float, float]], int]:
        env = dict(os.environ)
        if not self.config.jev_url or not self.config.jev_api_key(env):
            raise JudgeNotConfigured("JEV endpoint or key environment variable is not configured")
        self.requests_issued = 0
        candidates = [
            (
                f"{item.get('title')} | "
                f"{item.get('domain') or self._hostname(item.get('url'))} "
                f"| {str(item.get('summary') or '')[:220]}"
            )
            for item in items
        ]
        body = self._web_body(query=query, intent=intent, candidates=candidates)
        timeout = min(
            float(self.config.judge_timeout_seconds),
            max(0.1, float(timeout_seconds)),
        )
        try:
            async with JevClient(
                self.config.jev_url,
                self.config.jev_api_key(env),
                timeout=timeout,
                cooldown=shared_cooldown(self.config.jev_url),
            ) as client:
                posted = await client.post(
                    body,
                    attempt_timeout=timeout,
                    on_attempt=lambda: setattr(
                        self,
                        "requests_issued",
                        self.requests_issued + 1,
                    ),
                )
                response = posted.response
        except JevTransportError as exc:
            if exc.attempts:  # a request skipped during a cooldown costs nothing
                self.mark_missing_usage()
            raise JudgeUnavailable("JEV request failed", requests_used=exc.attempts) from None
        if not 200 <= response.status_code < 300:
            self.mark_missing_usage()
            raise JudgeUnavailable("JEV request failed", requests_used=1)
        try:
            payload = response.json()
        except (ValueError, json.JSONDecodeError):
            self.mark_missing_usage()
            raise JudgeUnavailable("JEV response was not JSON", requests_used=1) from None
        self._record_usage(payload)
        answers = payload.get("answers") if isinstance(payload, dict) else None
        if not isinstance(answers, dict):
            raise JudgeUnavailable(
                "JEV response did not contain an answers object",
                requests_used=1,
            )

        def probability(key: str) -> float:
            answer = answers.get(key)
            raw = answer.get("noul") if isinstance(answer, dict) else None
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                return 0.0
            return value if math.isfinite(value) and 0.0 <= value <= 1.0 else 0.0

        return [
            (
                probability(f"web{index}_relevance"),
                probability(f"web{index}_credibility"),
            )
            for index in range(1, len(candidates) + 1)
        ], 1

    def _web_body(
        self,
        *,
        query: str,
        intent: RetrievalIntent | None,
        candidates: Sequence[str],
    ) -> dict[str, Any]:
        prompts = LibrarySearchPrompts.section("web_fallback")
        questions: dict[str, dict[str, Any]] = {}
        for index in range(1, len(candidates) + 1):
            questions[f"web{index}_relevance"] = {
                "type": "noul",
                "instructions": LibrarySearchPrompts.render(prompts["web_relevance"], index=index),
            }
            questions[f"web{index}_credibility"] = {
                "type": "noul",
                "instructions": LibrarySearchPrompts.render(prompts["web_credibility"], index=index),
            }
        return {
            "model": self.config.jev_model,
            "state": self._state(query, intent, candidates),
            "questions": questions,
        }


class FallbackWebSearch:
    """Run the default search chain and one web-confidence judgment."""

    # A second query is only worth issuing when this much of the web budget remains.
    RETRY_MIN_REMAINING_SECONDS = 2.0

    def __init__(self, config: LibrarySearchConfig | None = None) -> None:
        self.config = config or LibrarySearchConfig.from_env()
        self.judge = FallbackJevClient(self.config)

    @staticmethod
    def _is_set_up() -> bool:
        from deeptutor.services.config import default_search_chain

        return bool(default_search_chain())

    @staticmethod
    def _alternate_query(primary: str, queries: Sequence[str]) -> str | None:
        primary_language = QueryText(primary).primary_language
        normalized = " ".join(primary.split())
        for candidate in queries:
            value = " ".join(str(candidate or "").split())
            if not value or value == normalized:
                continue
            language = QueryText(value).primary_language
            if (
                primary_language in {"zh", "en"}
                and language in {"zh", "en"}
                and language != primary_language
            ):
                return value
        return None

    @staticmethod
    def _rows(response: Mapping[str, Any]) -> list[dict[str, Any]]:
        raw_rows = response.get("search_results")
        if not isinstance(raw_rows, list):
            raw_rows = []
        rows: list[dict[str, Any]] = []
        for raw in raw_rows:
            if not isinstance(raw, Mapping):
                continue
            url = str(raw.get("url") or "").strip()
            title = str(raw.get("title") or "").strip()
            if not url or not title:
                continue
            try:
                parsed = urlsplit(url)
                hostname = str(parsed.hostname or "")
            except (TypeError, ValueError):
                continue
            if parsed.scheme not in {"http", "https"} or not hostname:
                continue
            excerpt = str(raw.get("content") or "").strip()
            rows.append(
                {
                    "url": url,
                    "title": title,
                    "summary": excerpt
                    or str(raw.get("snippet") or raw.get("source") or "").strip(),
                    "domain": hostname,
                }
            )
        return rows

    @staticmethod
    def _candidate_diagnostics(
        items: Sequence[Mapping[str, Any]],
        judgments: Sequence[tuple[float, float]] | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        scores = list(judgments or [])
        for index, item in enumerate(items):
            relevance: float | None = None
            credibility: float | None = None
            if index < len(scores):
                relevance, credibility = scores[index]
            accepted = (
                relevance is not None
                and credibility is not None
                and relevance >= _CONFIDENCE_THRESHOLD
                and credibility >= _CONFIDENCE_THRESHOLD
            )
            rows.append(
                {
                    "url": str(item.get("url") or ""),
                    "host": str(item.get("domain") or ""),
                    "title": " ".join(str(item.get("title") or "").split())[:80],
                    "relevance": relevance,
                    "credibility": credibility,
                    "accepted": accepted,
                }
            )
        return rows

    @staticmethod
    def _retry_query(variants: Sequence[str], used: Sequence[str]) -> str | None:
        """Pick the second web query from variants the pipeline already produced.

        Prefers the shortest distinct variant (the keyword-style rewrite).
        """
        taken = {" ".join(str(item).split()) for item in used}
        distinct: list[str] = []
        for candidate in variants:
            value = " ".join(str(candidate or "").split())
            if value and value not in taken and value not in distinct:
                distinct.append(value)
        return min(distinct, key=len, default=None)

    @staticmethod
    def _failure(
        reason: str,
        started: float,
        calls: int,
        queries_used: Sequence[str],
        items: Sequence[Mapping[str, Any]],
        judged: Sequence[tuple[float, float]],
        jev_requests: int,
    ) -> WebResult:
        return WebResult(
            status="error",
            reason=reason,
            jev_requests=jev_requests,
            search_calls=calls,
            seconds=time.monotonic() - started,
            queries=list(queries_used),
            candidates=FallbackWebSearch._candidate_diagnostics(items, judged),
        )

    @staticmethod
    async def _fetch(
        search_query: str,
        deadline_at: float,
    ) -> tuple[Mapping[str, Any] | None, str | None]:
        from deeptutor.services.config import DEFAULT_SEARCH_PROVIDER
        from deeptutor.services.search import web_search

        remaining = max(0.0, deadline_at - time.monotonic())
        try:
            response = await asyncio.wait_for(
                asyncio.to_thread(
                    web_search,
                    search_query,
                    provider=DEFAULT_SEARCH_PROVIDER,
                    allow_fallback=False,
                    time_limit=max(remaining - _JUDGE_SECONDS, remaining / 2),
                    max_results=_WEB_RESULT_LIMIT,
                ),
                timeout=remaining,
            )
        except TimeoutError:
            return None, "deadline"
        except Exception:
            return None, "web_search_failed"
        if not isinstance(response, Mapping) or response.get("error_code"):
            return None, "web_search_failed"
        return response, None

    async def _search(
        self,
        *,
        query: str,
        alternate_query: str | None,
        intent: RetrievalIntent | None,
        queries: Sequence[str],
        deadline_at: float,
        held_pages: _HeldPages,
    ) -> WebResult:
        started = time.monotonic()
        self.judge.reset_usage()
        if not self._is_set_up():
            return WebResult(
                status="error",
                reason="web_unconfigured",
                seconds=time.monotonic() - started,
            )
        if not self.judge.is_configured():
            return WebResult(
                status="error",
                reason="judge_unavailable",
                seconds=time.monotonic() - started,
            )
        query_list = [query]
        alternate = alternate_query or self._alternate_query(query, queries)
        if alternate:
            query_list.append(alternate)
        items: list[dict[str, Any]] = []
        judged: list[tuple[float, float]] = []
        seen_pages: set[str] = set()
        held = 0
        calls = 0
        attempts = 0
        queries_used: list[str] = []
        # The cross-language alternate already spends the second query.
        retried = bool(alternate)
        pending = list(query_list[:2])
        round_start = 0
        # After the first round, failures keep the first-round verdict.
        in_retry = False
        while True:
            retry_failed = False
            for search_query in pending:
                if len(items) - round_start >= _WEB_RESULT_LIMIT:
                    break
                if time.monotonic() >= deadline_at:
                    if in_retry:
                        retry_failed = True
                        break
                    return self._failure(
                        "deadline", started, calls, queries_used, items, judged, attempts
                    )
                calls += 1
                queries_used.append(search_query)
                response, error = await self._fetch(search_query, deadline_at)
                if response is None:
                    if in_retry:
                        retry_failed = True
                        break
                    return self._failure(
                        error or "web_search_failed",
                        started,
                        calls,
                        queries_used,
                        items,
                        judged,
                        attempts,
                    )
                for row in self._rows(response):
                    page = _page_key(row["url"])
                    if page in seen_pages or len(items) - round_start >= _WEB_RESULT_LIMIT:
                        continue
                    seen_pages.add(page)
                    if row in held_pages:
                        held += 1
                        continue
                    items.append(row)
            pending = []
            if retry_failed:
                del items[len(judged) :]
                break
            fresh = items[len(judged) :]
            if fresh:
                if time.monotonic() >= deadline_at:
                    if in_retry:
                        retry_failed = True
                        del items[len(judged) :]
                        break
                    return self._failure(
                        "deadline", started, calls, queries_used, items, judged, attempts
                    )
                try:
                    remaining = max(0.0, deadline_at - time.monotonic())
                    scores, used = await asyncio.wait_for(
                        self.judge.judge_web(
                            query=query,
                            intent=intent,
                            items=fresh,
                            timeout_seconds=remaining,
                        ),
                        timeout=remaining,
                    )
                except TimeoutError:
                    if self.judge.requests_issued:
                        self.judge.mark_missing_usage()
                    attempts += self.judge.requests_issued
                    if in_retry:
                        retry_failed = True
                        del items[len(judged) :]
                        break
                    return self._failure(
                        "deadline",
                        started,
                        calls,
                        queries_used,
                        items,
                        judged,
                        attempts,
                    )
                except JudgeNotConfigured:
                    if in_retry:
                        retry_failed = True
                        del items[len(judged) :]
                        break
                    return self._failure(
                        "judge_unavailable",
                        started,
                        calls,
                        queries_used,
                        items,
                        judged,
                        0,
                    )
                except JudgeUnavailable as exc:
                    attempts += max(0, int(exc.requests_used))
                    if in_retry:
                        retry_failed = True
                        del items[len(judged) :]
                        break
                    return self._failure(
                        "judge_unavailable",
                        started,
                        calls,
                        queries_used,
                        items,
                        judged,
                        attempts,
                    )
                judged.extend(scores)
                attempts += used
            if any(
                relevance >= _CONFIDENCE_THRESHOLD and credibility >= _CONFIDENCE_THRESHOLD
                for relevance, credibility in judged
            ):
                break
            if retried:
                break
            retried = True
            if deadline_at - time.monotonic() < self.RETRY_MIN_REMAINING_SECONDS:
                break
            retry_query = self._retry_query(queries, queries_used)
            if retry_query is None:
                break
            pending = [retry_query]
            in_retry = True
            round_start = len(items)

        if not items:
            return WebResult(
                status="rejected",
                reason="no_results",
                search_calls=calls,
                seconds=time.monotonic() - started,
                queries=list(queries_used),
                candidates=[],
                retry_failed=retry_failed,
                held=held,
            )

        accepted: list[dict[str, Any]] = []
        for item, (relevance, credibility) in zip(items, judged, strict=False):
            if relevance < _CONFIDENCE_THRESHOLD or credibility < _CONFIDENCE_THRESHOLD:
                continue
            score = round(relevance * credibility, 6)
            summary = item["summary"] or item["title"]
            accepted.append(
                {
                    **item,
                    "chunk_id": web_chunk_id(item["url"], item["summary"]),
                    "text": summary,
                    "content": summary,
                    "snippet": summary,
                    "page": None,
                    "page_index": None,
                    "document_key": None,
                    "source_type": "web",
                    "origin": "web",
                    "score": score,
                    "jev_score": score,
                    "relevance": relevance,
                    "credibility": credibility,
                }
            )
        accepted.sort(key=lambda item: (-float(item["score"]), str(item["url"])))
        sources = accepted[:_WEB_SOURCE_LIMIT]
        diagnostics = self._candidate_diagnostics(items, judged)
        reason = "qualified" if sources else "low_confidence"
        return WebResult(
            status="accepted" if sources else "rejected",
            reason=reason,
            sources=sources,
            jev_requests=attempts,
            search_calls=calls,
            seconds=time.monotonic() - started,
            queries=list(queries_used),
            candidates=diagnostics,
            retry_failed=retry_failed,
            held=held,
        )

    async def search(
        self,
        *,
        query: str,
        alternate_query: str | None,
        intent: RetrievalIntent | None,
        queries: Sequence[str],
        deadline_at: float,
        exclude_chunk_ids: Sequence[str] = (),
    ) -> WebResult:
        """Run the web level without allowing implementation errors to escape.

        Pages behind ``exclude_chunk_ids`` are dropped before they are judged.
        """
        started = time.monotonic()
        try:
            result = await self._search(
                query=query,
                alternate_query=alternate_query,
                intent=intent,
                queries=queries,
                deadline_at=deadline_at,
                held_pages=_HeldPages(exclude_chunk_ids),
            )
            return replace(
                result,
                input_tokens=self.judge.input_tokens,
                cost=self.judge.cost,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            if self.judge.requests_issued:
                self.judge.mark_missing_usage()
            return replace(
                WebResult(
                    status="error",
                    reason="web_search_failed",
                    seconds=time.monotonic() - started,
                ),
                input_tokens=self.judge.input_tokens,
                cost=self.judge.cost,
            )


__all__ = ["FallbackJevClient", "FallbackWebSearch", "WebResult"]
