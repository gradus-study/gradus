"""Loopback SearXNG category bridge backed by OpenRouter JEV 1.14."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time

from classifier_prompt import (
    ABSTAIN_CATEGORY,
    ALLOWED_CATEGORIES,
    CLASSIFIER_INSTRUCTIONS,
    NO_BROADEN_CATEGORIES,
    ClassifierPrompt,
)
from flask import Flask, Response, request
import requests

logger = logging.getLogger("searxng_bridge")


class BridgeSettings:
    """Runtime-only bridge configuration; credential values are never logged."""

    JEV_URL = os.getenv(
        "BRIDGE_JEV_URL",
        "https://openrouter.ai/api/alpha/decisions",
    )
    JEV_KEY = os.getenv("BRIDGE_JEV_API_KEY", "")
    # Standalone image: keep the fallback aligned with deeptutor/services/jev/config.py.
    JEV_MODEL = os.getenv("BRIDGE_JEV_MODEL", "typesafe/jev-1.16")
    CRITERIA_LANG = os.getenv("CRITERIA_LANG", "zh")
    EXTRA_CATEGORY = os.getenv("EXTRA_CATEGORY", "general")
    CJK_IT_REMAP = os.getenv("CJK_IT_REMAP", "general")
    SEARXNG_BASE = os.getenv(
        "SEARXNG_BASE",
        os.getenv("SEARXNG_URL", "http://127.0.0.1:8888"),
    ).rstrip("/")
    REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "15"))
    CACHE_TTL = float(os.getenv("CACHE_TTL", "300"))
    BRIDGE_HOST = os.getenv("BRIDGE_HOST", "0.0.0.0")
    BRIDGE_PORT = int(os.getenv("BRIDGE_PORT", "5000"))


class QueryClassifier:
    """Cached choice classification with conservative failure behavior."""

    _cache: dict[str, tuple[float, str]] = {}
    _cjk = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf000-\ufaff\uac00-\ud7af]")
    _criteria = ClassifierPrompt.build_criteria(BridgeSettings.CRITERIA_LANG)

    @classmethod
    def _cached(cls, query: str) -> str | None:
        item = cls._cache.get(query)
        if item is None:
            return None
        created, category = item
        if time.time() - created < BridgeSettings.CACHE_TTL:
            return category
        cls._cache.pop(query, None)
        return None

    @classmethod
    def _store(cls, query: str, category: str) -> None:
        if len(cls._cache) >= 500:
            now = time.time()
            cls._cache = {
                key: value
                for key, value in cls._cache.items()
                if now - value[0] < BridgeSettings.CACHE_TTL * 2
            }
        cls._cache[query] = (time.time(), category)

    @classmethod
    def final_categories(cls, primary: str, query: str) -> str:
        value = primary
        if (
            BridgeSettings.CJK_IT_REMAP
            and value == "it"
            and cls._cjk.search(query)
        ):
            value = BridgeSettings.CJK_IT_REMAP
        extra = BridgeSettings.EXTRA_CATEGORY
        if (
            extra
            and value != extra
            and value not in NO_BROADEN_CATEGORIES
        ):
            return f"{value},{extra}"
        return value

    @classmethod
    def classify(cls, query: str) -> str:
        if not query.strip():
            logger.info(
                "search request query=%r cache_hit=false categories=%s",
                query[:80],
                ABSTAIN_CATEGORY,
            )
            return ABSTAIN_CATEGORY
        cached = cls._cached(query)
        if cached is not None:
            logger.info(
                "search request query=%r cache_hit=true categories=%s",
                query[:80],
                cached,
            )
            return cached
        logger.info(
            "search request query=%r cache_hit=false",
            query[:80],
        )
        if not BridgeSettings.JEV_KEY:
            logger.warning(
                "JEV key is not configured; using categories=%s",
                ABSTAIN_CATEGORY,
            )
            logger.info("final categories=%s", ABSTAIN_CATEGORY)
            return ABSTAIN_CATEGORY
        payload = {
            "model": BridgeSettings.JEV_MODEL,
            "state": query,
            "questions": {
                "category": {
                    "type": "choice",
                    "instructions": CLASSIFIER_INSTRUCTIONS,
                    "criteria": cls._criteria,
                }
            },
        }
        headers = {
            "Authorization": f"Bearer {BridgeSettings.JEV_KEY}",
            "Content-Type": "application/json",
        }
        started = time.monotonic()
        try:
            response = requests.post(
                BridgeSettings.JEV_URL,
                headers=headers,
                json=payload,
                timeout=BridgeSettings.REQUEST_TIMEOUT,
            )
        except requests.Timeout:
            logger.warning(
                "JEV request timed out after %.3fs; using categories=%s",
                time.monotonic() - started,
                ABSTAIN_CATEGORY,
            )
            return ABSTAIN_CATEGORY
        except requests.RequestException as exc:
            logger.warning(
                "JEV network error=%s after %.3fs; using categories=%s",
                type(exc).__name__,
                time.monotonic() - started,
                ABSTAIN_CATEGORY,
            )
            return ABSTAIN_CATEGORY
        elapsed = time.monotonic() - started
        logger.info("JEV request elapsed=%.3fs status=%d", elapsed, response.status_code)
        if response.status_code != 200:
            logger.warning(
                "JEV returned HTTP %d; using categories=%s",
                response.status_code,
                ABSTAIN_CATEGORY,
            )
            return ABSTAIN_CATEGORY
        try:
            body = response.json()
            if not isinstance(body, dict):
                logger.warning(
                    "JEV response parse failed: body is not an object; "
                    "using categories=%s",
                    ABSTAIN_CATEGORY,
                )
                return ABSTAIN_CATEGORY
            answers = body.get("answers")
            if not isinstance(answers, dict):
                logger.warning(
                    "JEV response parse failed: answers is not an object; "
                    "using categories=%s",
                    ABSTAIN_CATEGORY,
                )
                return ABSTAIN_CATEGORY
            answer = answers.get("category")
            if not isinstance(answer, dict):
                logger.warning(
                    "JEV response parse failed: category is not an object; "
                    "using categories=%s",
                    ABSTAIN_CATEGORY,
                )
                return ABSTAIN_CATEGORY
            choice = str(answer.get("choice") or "").strip().lower()
            probabilities = answer.get("probabilities")
            if probabilities is None:
                probabilities = {}
            if not isinstance(probabilities, dict):
                logger.warning(
                    "JEV response parse failed: probabilities is not an object; "
                    "using categories=%s",
                    ABSTAIN_CATEGORY,
                )
                return ABSTAIN_CATEGORY
            if choice not in ALLOWED_CATEGORIES:
                legal = {
                    str(key): value
                    for key, value in probabilities.items()
                    if key in ALLOWED_CATEGORIES
                }
                choice = (
                    max(legal, key=lambda key: float(legal[key]))
                    if legal
                    else ABSTAIN_CATEGORY
                )
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            logger.warning(
                "JEV response parse failed error=%s; using categories=%s",
                type(exc).__name__,
                ABSTAIN_CATEGORY,
            )
            return ABSTAIN_CATEGORY
        category = cls.final_categories(choice, query)
        cls._store(query, category)
        logger.info("final categories=%s", category)
        return category


class SearxngBridgeApp:
    """Flask endpoint that classifies then forwards SearXNG JSON search."""

    app = Flask(__name__)

    @staticmethod
    def search() -> Response:
        params = {key: value for key, value in request.args.items()}
        query = params.get("q", "")
        category = QueryClassifier.classify(query)
        params["categories"] = category
        params.setdefault("format", "json")
        try:
            response = requests.get(
                f"{BridgeSettings.SEARXNG_BASE}/search",
                params=params,
                timeout=BridgeSettings.REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            logger.warning(
                "SearXNG forwarding failed error=%s",
                type(exc).__name__,
            )
            return Response(
                json.dumps({"error": {"code": "searxng_unreachable"}}),
                status=502,
                content_type="application/json",
            )
        if response.status_code >= 400:
            logger.warning(
                "SearXNG forwarding returned HTTP %d",
                response.status_code,
            )
        return Response(
            response.content,
            status=response.status_code,
            content_type=response.headers.get(
                "Content-Type",
                "application/json",
            ),
        )

    @staticmethod
    def health() -> Response:
        return Response(
            json.dumps({"status": "ok"}),
            status=200,
            content_type="application/json",
        )

    @classmethod
    def run(cls) -> None:
        logging.basicConfig(
            level=logging.INFO,
            format="[Bridge] %(asctime)s - %(levelname)s - %(message)s",
            stream=sys.stdout,
        )
        cls.app.run(
            host=BridgeSettings.BRIDGE_HOST,
            port=BridgeSettings.BRIDGE_PORT,
        )


SearxngBridgeApp.app.add_url_rule(
    "/search",
    endpoint="search",
    view_func=SearxngBridgeApp.search,
    methods=["GET"],
)
SearxngBridgeApp.app.add_url_rule(
    "/health",
    endpoint="health",
    view_func=SearxngBridgeApp.health,
    methods=["GET"],
)
app = SearxngBridgeApp.app

if __name__ == "__main__":
    SearxngBridgeApp.run()
