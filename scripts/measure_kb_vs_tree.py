#!/usr/bin/env python3
"""Measure unchanged KB and service-chain retrieval.

Run in the app container, with its normal runtime home and environment:
    python scripts/measure_kb_vs_tree.py --kb <name> --n 40 --out /tmp/kb-vs-tree

No student records are used. Output contains source locators, not retrieved text.
Question generation uses one DeepSeek request per sampled section, cached even
when rejected. Reusing --out with the same KB/catalog/seed/N makes no generation
requests. Retrieval itself still makes its normal model and web requests.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict, deque
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import time
from typing import Any
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CACHE_VERSION = 1
LAYERS = ("kb", "chain")
GENERATION_MODEL = "deepseek-flash"


class MeasurementError(ValueError):
    """An operator-facing message with no provider payload or book text."""


@dataclass(frozen=True)
class Section:
    document_key: str
    source_digest: str
    discipline: str
    start_page: int
    end_page: int
    heading: str

    @property
    def id(self) -> str:
        payload = json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:24]

    def gold(self) -> dict[str, Any]:
        return {
            "document_key": self.document_key,
            "source_digest": self.source_digest,
            "start_page": self.start_page,
            "end_page": self.end_page,
        }


def sample_sections(sections: Sequence[Section], n: int, seed: int) -> list[Section]:
    """Round-robin disciplines, then books, then shuffled sections without replacement."""
    if n <= 0:
        raise MeasurementError("N must be positive")
    unique = {section.id: section for section in sections}
    if n > len(unique):
        raise MeasurementError(f"requested {n} sections; only {len(unique)} eligible sections")
    rng = random.Random(seed)
    groups: dict[str, dict[str, list[Section]]] = defaultdict(lambda: defaultdict(list))
    for section in sorted(unique.values(), key=lambda item: item.id):
        groups[section.discipline][section.document_key].append(section)
    queues: dict[str, deque[deque[Section]]] = {}
    for discipline, books in sorted(groups.items()):
        book_queues = []
        for _book, rows in sorted(books.items()):
            rng.shuffle(rows)
            book_queues.append(deque(rows))
        rng.shuffle(book_queues)
        queues[discipline] = deque(book_queues)
    disciplines = list(queues)
    rng.shuffle(disciplines)
    active = deque(disciplines)
    chosen = []
    while len(chosen) < n:
        discipline = active.popleft()
        books = queues[discipline]
        rows = books.popleft()
        chosen.append(rows.popleft())
        if rows:
            books.append(rows)
        if books:
            active.append(discipline)
    return chosen


def gold_match(source: Mapping[str, Any], gold: Mapping[str, Any]) -> bool:
    """Only explicit zero-based physical pages of the same book count."""
    page = source.get("page_index")
    if type(page) is not int or source.get("document_key") != gold["document_key"]:
        return False
    digest = source.get("source_digest")
    if digest and digest != gold.get("source_digest"):
        return False
    if "web" in (source.get("source_identity"), source.get("origin"), source.get("source_type")):
        return False
    return gold["start_page"] <= page <= gold["end_page"]


def first_rank(sources: Sequence[Mapping[str, Any]], gold: Mapping[str, Any]) -> int | None:
    return next((i for i, row in enumerate(sources, 1) if gold_match(row, gold)), None)


def percentile(values: Sequence[float], quantile: float) -> float | None:
    """Linear interpolation between ordered observations."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def usage_sum(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Do not turn partial/unknown billing into a zero-cost total."""
    result: dict[str, Any] = {"calls": len(rows)}
    for name in ("input_tokens", "output_tokens", "cost"):
        total, known_sum, known_calls, complete = 0, 0, 0, True
        for row in rows:
            value = row.get(name)
            valid = type(value) in (int, float) and math.isfinite(value) and value >= 0
            complete = complete and valid
            total += value if valid else 0
            known_sum += row.get(f"{name}_known_sum", value if valid else 0)
            known_calls += row.get(f"{name}_known_calls", int(valid))
        result[name] = total if complete else None
        result[f"{name}_known_sum"] = known_sum
        result[f"{name}_known_calls"] = known_calls
    return result


def summarize(records: Sequence[Mapping[str, Any]], ks: Sequence[int]) -> dict[str, Any]:
    layers = {}
    for layer in LAYERS:
        observations = [row["runs"][layer] for row in records]
        ranks = [
            None if obs.get("error") else first_rank(obs["sources"], row["gold"])
            for obs, row in zip(observations, records, strict=True)
        ]
        count = len(records)
        layers[layer] = {
            "n": count,
            "errors": sum(bool(obs.get("error")) for obs in observations),
            "recall": {
                str(k): sum(rank is not None and rank <= k for rank in ranks) / count
                if count
                else None
                for k in ks
            },
            "mrr": sum(1 / rank if rank else 0 for rank in ranks) / count if count else None,
            "p50_seconds": percentile([obs["seconds"] for obs in observations], 0.5),
            "p90_seconds": percentile([obs["seconds"] for obs in observations], 0.9),
            "jev_usage": usage_sum([obs["jev_usage"] for obs in observations]),
            "writer_usage": usage_sum([obs["writer_usage"] for obs in observations]),
            "final_counts": dict(Counter(obs.get("final", "unknown") for obs in observations)),
            "status_counts": dict(Counter(obs.get("status", "unknown") for obs in observations)),
        }
        layers[layer]["jev_usage"]["requests"] = sum(
            obs["jev_usage"].get("requests", 0) for obs in observations
        )
        layers[layer]["writer_usage"]["calls"] = sum(
            obs["writer_usage"]["calls"] for obs in observations
        )
    rescue: dict[str, Any] = {}
    for k in ks:
        valid = [row for row in records if not row["runs"]["kb"].get("error")]
        misses = [
            row for row in valid if not first_rank(row["runs"]["kb"]["sources"][:k], row["gold"])
        ]
        hits = sum(
            not row["runs"]["chain"].get("error")
            and bool(first_rank(row["runs"]["chain"]["sources"][:k], row["gold"]))
            for row in misses
        )
        actual = [
            row
            for row in records
            if not row["runs"]["chain"].get("error")
            and not row["runs"]["chain"].get("kb_error")
            and "kb_sources" in row["runs"]["chain"]
            and not first_rank(row["runs"]["chain"]["kb_sources"][:k], row["gold"])
        ]
        actual_hits = sum(
            bool(first_rank(row["runs"]["chain"]["sources"][:k], row["gold"])) for row in actual
        )
        rescue[str(k)] = {
            "kb_valid": len(valid),
            "kb_errors_excluded": len(records) - len(valid),
            "kb_misses": len(misses),
            "chain_hits": hits,
            "chain_errors_on_kb_miss": sum(
                bool(row["runs"]["chain"].get("error")) for row in misses
            ),
            "rate": hits / len(misses) if misses else None,
            "actual_chain_kb_misses": len(actual),
            "actual_chain_hits": actual_hits,
            "actual_chain_rate": actual_hits / len(actual) if actual else None,
        }
    return {"layers": layers, "chain_on_kb_miss": rescue}


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def heading_terms(heading: str) -> set[str]:
    """Avoid content words and CJK bigrams; ignore numbering and English stop words."""
    text = re.sub(r"第[一二三四五六七八九十百零〇两\d]+[章节]", "", normalize(heading))
    stop = {"the", "and", "for", "with", "from", "into", "chapter", "section", "introduction"}
    terms = set(re.findall(r"[a-z]{3,}", text)) - stop
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        terms.update(run[i : i + 2] for i in range(len(run) - 1))
    return terms


def validate_question(question: str, heading: str, excerpt: str) -> str | None:
    text = normalize(question)
    if not 10 <= len(question) <= 200 or "\n" in question:
        return "invalid_length_or_multiline"
    if any(
        re.search(rf"\b{re.escape(term)}\b", text) if term.isascii() else term in text
        for term in heading_terms(heading)
    ):
        return "heading_words_copied"
    body = normalize(excerpt)
    if any(text[i : i + 24] in body for i in range(max(0, len(text) - 23))):
        return "body_quoted"
    return None


def body_excerpt(contents: Sequence[str], heading: str) -> str:
    """Remove the heading and markup before selecting at most 200 body characters."""
    pieces = []
    for content in contents:
        for line in content.splitlines():
            stripped = line.strip().lstrip("#").strip()
            if stripped and normalize(stripped) != normalize(heading):
                pieces.append(stripped.replace(heading, "").strip())
    return " ".join(" ".join(pieces).split())[:200]


def external_path(path: Path, repo: Path = ROOT) -> Path:
    resolved = path.expanduser().resolve()
    if resolved.is_relative_to(repo.resolve()):
        raise MeasurementError("output and cache paths must be outside the repository")
    return resolved


def write_json(path: Path, payload: Any) -> None:
    target = external_path(path)
    temporary = external_path(path.with_suffix(path.suffix + ".tmp"))
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(target)


def load_cache(path: Path, settings: Mapping[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return {"version": CACHE_VERSION, "settings": dict(settings), "questions": {}}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("version") != CACHE_VERSION or payload.get("settings") != settings:
        raise MeasurementError(
            "question cache settings/catalog changed; use a different --out directory"
        )
    if not isinstance(payload.get("questions"), dict):
        raise MeasurementError("invalid question cache")
    return payload


async def generate_question(section: Section, excerpt: str) -> tuple[str, dict[str, Any]]:
    """One request, no retries, with credentials only from the process environment."""
    import httpx

    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise MeasurementError("DEEPSEEK_API_KEY is required for uncached questions")
    prompt = (
        "Write ONE natural student question answerable from the body excerpt below. "
        "Ask about a concrete mechanism, consequence, or application using a paraphrase. "
        "Do not mention a book, section, heading, page, excerpt, or retrieval. "
        "Do not quote the body. Avoid ALL content words of the heading (including Chinese "
        "two-character terms); use everyday descriptions instead. "
        "Use the body's language, at most 160 characters. Return only the question, one line.\n"
        f"Forbidden heading: {section.heading}\nBody excerpt: {excerpt}"
    )
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            "https://api.deepseek.com/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": GENERATION_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 240,
                "thinking": {"type": "disabled"},
            },
        )
        response.raise_for_status()
        payload = response.json()
    question = payload["choices"][0]["message"]["content"].strip()
    usage = payload.get("usage") or {}
    reported = {}
    for name, key in (
        ("input_tokens", "prompt_tokens"),
        ("output_tokens", "completion_tokens"),
        ("cost", "cost"),
    ):
        value = usage.get(key)
        reported[name] = (
            value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
        )
    return question, reported


async def prepare_questions(
    sections: Sequence[Section],
    excerpts: Mapping[str, str],
    cache: dict[str, Any],
    cache_path: Path,
    generator: Any = generate_question,
) -> list[dict[str, Any]]:
    for section in sections:
        if section.id in cache["questions"]:
            continue
        excerpt = excerpts[section.id][:200]
        entry: dict[str, Any] = {
            "id": section.id,
            "gold": section.gold(),
            "discipline": section.discipline,
            "excerpt": excerpt,
        }
        try:
            question, usage = await generator(section, excerpt)
            reason = validate_question(question, section.heading, excerpt)
            entry.update(status="rejected" if reason else "ready", reason=reason, usage=usage)
            if not reason:
                entry["question"] = question
        except Exception as exc:
            # Exceptions can contain requests, keys or provider response bodies.
            entry.update(
                status="error",
                reason=type(exc).__name__,
                usage={
                    "input_tokens": None,
                    "output_tokens": None,
                    "cost": None,
                },
            )
        cache["questions"][section.id] = entry
        write_json(cache_path, cache)
        print(f"questions cached: {len(cache['questions'])}/{len(sections)}", file=sys.stderr)
    return [
        cache["questions"][section.id]
        for section in sections
        if cache["questions"][section.id]["status"] == "ready"
    ]


def collect_sections(resource: Any, row_scope: Any) -> tuple[list[Section], dict[str, str], dict]:
    from deeptutor.services.rag.kb_paths import resolve_kb_dir
    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
    from deeptutor.services.rag.pipelines.library_search.discipline_filter import (
        load_discipline_index,
    )
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    disciplines = {
        key: discipline
        for discipline, keys in load_discipline_index(
            resolve_kb_dir(resource.base_dir, resource.name)
        ).items()
        for key in keys
    }
    documents, _storage_dir, database = TreeCatalogBuilder.build(resource)
    sections, excerpts = [], {}
    stats: Counter[str] = Counter(books=len(documents))
    connection = storage.connect_database(database, read_only=True)
    try:
        for index, document in enumerate(sorted(documents, key=lambda item: item.document_key), 1):
            catalog = TreeCatalogBuilder.cached_document_sections(resource, document.document_key)
            if catalog is None:
                catalog = TreeCatalogBuilder.document_sections(resource, document.document_key)
            if catalog is None:
                stats["books_without_catalog"] += 1
                continue
            stats["truncated_catalogs"] += int(catalog.truncated)
            for item in catalog.sections:
                start, end = item.get("start_page"), item.get("end_page")
                if (
                    item.get("locator_kind") != "page"
                    or type(start) is not int
                    or type(end) is not int
                    or start < 0
                    or end < start
                ):
                    stats["sections_without_physical_pages"] += 1
                    continue
                section = Section(
                    document.document_key,
                    document.source_digest,
                    disciplines.get(document.document_key, "unknown"),
                    start,
                    end,
                    item["title"],
                )
                rows = connection.execute(
                    "SELECT page_index, substr(content, 1, 1200) FROM chunks "
                    "WHERE document_key=? AND source_digest=? AND page_index BETWEEN ? AND ? "
                    "ORDER BY page_index, id LIMIT 16",
                    (section.document_key, section.source_digest, start, end),
                ).fetchall()
                # Gold must be observable under the same answer-material exclusion as retrieval.
                contents = [
                    content
                    for page, content in rows
                    if not row_scope.blocks(
                        {"document_key": section.document_key, "page_index": page}
                    )
                ]
                excerpt = body_excerpt(contents, section.heading)
                if len(excerpt) < 60:
                    stats["sections_without_body"] += 1
                    continue
                sections.append(section)
                excerpts[section.id] = excerpt
            print(f"catalog books: {index}/{len(documents)}", file=sys.stderr)
    finally:
        connection.close()
    stats["eligible_sections"] = len({section.id for section in sections})
    return sections, excerpts, dict(stats)


def locator(source: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: source.get(key)
        for key in (
            "document_key",
            "source_digest",
            "page_index",
            "chunk_id",
            "source_type",
            "origin",
            "source_identity",
        )
    }


def level_metadata(level: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: level.get(key)
        for key in (
            "level",
            "status",
            "reason",
            "seconds",
            "jev_requests",
            "search_calls",
            "input_tokens",
            "cost",
        )
    }


@contextmanager
def writer_meter():
    """Observe existing calls without changing their arguments, replies or retry policy."""
    from deeptutor.services.rag.pipelines.library_search.writer_llm import DeepSeekResponsesClient

    original = DeepSeekResponsesClient.complete_with_usage
    usage: list[dict[str, Any]] = []

    async def observed(self, *args, **kwargs):
        try:
            text, reported = await original(self, *args, **kwargs)
        except Exception:
            usage.append({})
            raise
        usage.append(reported)
        return text, reported

    DeepSeekResponsesClient.complete_with_usage = observed
    try:
        yield usage
    finally:
        DeepSeekResponsesClient.complete_with_usage = original


class NoCourseBooks:
    def books_for_turn(self, turn_id: str) -> tuple:
        return ()


class RecordingSearcher:
    """Observe the chain's own KB result; never reuse an independent run."""

    def __init__(self, searcher: Any):
        self.searcher = searcher
        self.results: list[dict[str, Any]] = []

    async def search(self, **kwargs):
        result = await self.searcher.search(**kwargs)
        self.results.append(result)
        return result


def _qgate_status(result: Mapping[str, Any]) -> str:
    retrieval = result.get("retrieval")
    retrieval = retrieval if isinstance(retrieval, Mapping) else {}
    qgate = retrieval.get("qgate")
    qgate = qgate if isinstance(qgate, Mapping) else {}
    status = str(qgate.get("status") or "").strip().lower()
    return status if status in {"passed", "failed", "unavailable"} else "passed"


def _judge_requests(result: Mapping[str, Any]) -> int:
    retrieval = result.get("retrieval")
    retrieval = retrieval if isinstance(retrieval, Mapping) else {}
    for key in ("judge_requests", "judge_calls"):
        try:
            return max(0, int(retrieval.get(key) or 0))
        except (TypeError, ValueError):
            continue
    return 0


def _judge_usage(result: Mapping[str, Any]) -> tuple[int, float | None]:
    retrieval = result.get("retrieval")
    retrieval = retrieval if isinstance(retrieval, Mapping) else {}
    usage = retrieval.get("jev_usage")
    if isinstance(usage, Mapping):
        raw_tokens = usage.get("input_tokens")
        input_tokens = (
            max(0, int(raw_tokens))
            if isinstance(raw_tokens, (int, float)) and not isinstance(raw_tokens, bool)
            else 0
        )
        raw_cost = usage.get("cost")
        cost = (
            max(0.0, float(raw_cost))
            if isinstance(raw_cost, (int, float))
            and not isinstance(raw_cost, bool)
            and math.isfinite(float(raw_cost))
            else None
        )
        return input_tokens, cost
    return 0, (None if _judge_requests(result) > 0 else 0.0)


async def measure_one(
    layer: str,
    question: Mapping[str, Any],
    service: Any,
    resource: Any,
    row_scope: Any,
    top_k: int,
) -> dict[str, Any]:
    from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
    from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Request

    request = RetrievalSearchV5Request(
        schema_version="dt.retrieval_search.v5",
        material_kind="reference",
        grant=RetrievalGrantSigner("local-measurement").issue(
            "local-admin",
            "",
            [resource.name],
            "kb-vs-tree-measurement",
            3600,
        ),
        user_id="local-admin",
        workspace="",
        turn_id="kb-vs-tree-measurement",
        kb_names=[resource.name],
        query=question["question"],
        top_k=top_k,
    )
    # No intent/type constraint: measure content recall, without inventing a gold material type.
    total_seconds, _web_seconds = service._fallback_deadlines()
    service._searcher.results.clear()
    observation: dict[str, Any] = {"sources": [], "levels": [], "final": layer, "error": None}
    jev: dict[str, Any] = {"input_tokens": None, "output_tokens": None, "cost": None}
    with writer_meter() as writer:
        started = time.monotonic()
        try:
            if layer == "kb":
                result = await asyncio.wait_for(
                    service._search_selected(request, resource.name, top_k, None, row_scope),
                    timeout=total_seconds,
                )
                observation["status"] = _qgate_status(result)
                observation["error"] = result.get("error_type")
                observation["sources"] = [locator(row) for row in result.get("sources") or []]
                tokens, cost = _judge_usage(result)
                jev.update(input_tokens=tokens, cost=cost, requests=_judge_requests(result))
            else:
                result = (await service.handle(request)).model_dump(mode="json", exclude_unset=True)
                observation.update(
                    final=result["outcome"],
                    reason_code=result["reason_code"],
                    notes=result["notes"],
                    sources=[locator(row) for row in result.get("sources") or []],
                )
                if any(note.startswith("Textbook routing completed") for note in result["notes"]):
                    observation["error"] = "requested_kb_not_routed"
                observation["status"] = "error" if observation["error"] else "completed"
                kb_results = service._searcher.results
                if kb_results:
                    observation["kb_sources"] = [
                        locator(row) for row in row_scope.keep(kb_results[-1].get("sources") or [])
                    ]
                    observation["kb_error"] = kb_results[-1].get("error_type")
                # V2 exposes execution outcomes, not internal per-level billing.
        except Exception as exc:
            observation["error"] = type(exc).__name__
            observation["final"] = "error"
        observation["seconds"] = time.monotonic() - started
    observation["jev_usage"] = jev
    observation["writer_usage"] = usage_sum(writer)
    return observation


def markdown_report(report: Mapping[str, Any]) -> str:
    def display(value):
        return "unknown" if value is None else f"{value:.4f}"

    summary = report["summary"]
    ks = report["settings"]["ks"]
    columns = [
        "Layer",
        "N",
        "Errors",
        *[f"Recall@{k}" for k in ks],
        "MRR",
        "p50 s",
        "p90 s",
        "JEV input tokens",
        "JEV cost",
        "Writer input tokens",
        "Writer output tokens",
        "Writer cost",
    ]
    lines = [
        "# KB vs chain measurement",
        "",
        "| " + " | ".join(columns) + " |",
        "|" + "|".join("---" for _ in columns) + "|",
    ]
    for layer, metrics in summary["layers"].items():
        values = [
            layer,
            str(metrics["n"]),
            str(metrics["errors"]),
            *[display(metrics["recall"][str(k)]) for k in ks],
            display(metrics["mrr"]),
            display(metrics["p50_seconds"]),
            display(metrics["p90_seconds"]),
            str(metrics["jev_usage"]["input_tokens"]),
            display(metrics["jev_usage"]["cost"]),
            str(metrics["writer_usage"]["input_tokens"]),
            str(metrics["writer_usage"]["output_tokens"]),
            display(metrics["writer_usage"]["cost"]),
        ]
        lines.append("| " + " | ".join(values) + " |")
    lines += [
        "",
        "| k | KB misses (valid KB runs) | Chain hits | Rate | Chain KB misses | "
        "Actual chain hits |",
        "|---|---|---|---|---|---|",
    ]
    for k, metrics in summary["chain_on_kb_miss"].items():
        lines.append(
            f"| {k} | {metrics['kb_misses']} | {metrics['chain_hits']} | {display(metrics['rate'])}"
            f" | {metrics['actual_chain_kb_misses']} | {metrics['actual_chain_hits']} |"
        )
    lines += [
        "",
        f"Chain final levels: {json.dumps(summary['layers']['chain']['final_counts'])}.",
        f"Question generation/cache statuses: {json.dumps(report['question_statuses'])}.",
        "",
        *[f"- {note}" for note in report["limits"]],
        "",
    ]
    return "\n".join(lines)


async def run(args: argparse.Namespace) -> int:
    from deeptutor.access.knowledge import resolve_for_rag
    from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
    from deeptutor.adapters.tm_service.retrieval_purpose import KbPurposeResolver
    from deeptutor.adapters.tm_service.retrieval_service import (
        LibrarySearchKbSearcher,
        TmRetrievalService,
    )
    from deeptutor.services.rag.factory import LIBRARY_SEARCH_PROVIDER
    from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
    from deeptutor.services.rag.service import RAGService

    out = external_path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name in ("questions.json", "results.json", "summary.md"):
        external_path(out / name)
    resource = resolve_for_rag(args.kb)
    if resource is None or KbPurposeResolver.read(resource)[0] != "textbook":
        raise MeasurementError("requested KB must resolve to a textbook-purpose knowledge base")
    if RAGService(kb_base_dir=str(resource.base_dir))._resolve_provider(resource.name) != (
        LIBRARY_SEARCH_PROVIDER
    ):
        raise MeasurementError("requested KB must use the library_search provider")
    if not LibrarySearchConfig.from_env().is_configured():
        raise MeasurementError("JEV URL and its runtime environment key must be configured")
    service = TmRetrievalService(
        RetrievalGrantVerifier("local-measurement"),
        RecordingSearcher(LibrarySearchKbSearcher()),
        course_books=NoCourseBooks(),
    )
    from deeptutor.services.rag.pipelines.library_search.row_scope import RowScope

    row_scope = RowScope()
    sections, excerpts, catalog_stats = await asyncio.to_thread(
        collect_sections, resource, row_scope
    )
    sampled = sample_sections(sections, args.n, args.seed)
    settings = {
        "kb": resource.name,
        "n": args.n,
        "seed": args.seed,
        "generation_model": GENERATION_MODEL,
        "section_ids": [section.id for section in sampled],
    }
    cache_path = out / "questions.json"
    cache = load_cache(cache_path, settings)
    if any(section.id not in cache["questions"] for section in sampled):
        if not os.environ.get("DEEPSEEK_API_KEY", "").strip():
            raise MeasurementError("DEEPSEEK_API_KEY is required for uncached questions")
    questions = await prepare_questions(sampled, excerpts, cache, cache_path)
    print(f"usable questions: {len(questions)}/{args.n}", file=sys.stderr)
    ks = sorted({5, 10, *args.k})
    records = []
    rng = random.Random(args.seed)
    for index, question in enumerate(questions, 1):
        order = list(LAYERS)
        rng.shuffle(order)
        record = {
            "id": question["id"],
            "gold": question["gold"],
            "discipline": question["discipline"],
            "order": order,
            "runs": {},
        }
        for layer in order:
            record["runs"][layer] = await measure_one(
                layer, question, service, resource, row_scope, max(ks)
            )
        records.append(record)
        # Preserve completed observations if a later query/run is interrupted.
        write_json(
            out / "results.json", {"complete": False, "settings": settings, "records": records}
        )
        print(f"measured: {index}/{len(questions)}", file=sys.stderr)
    report = {
        "complete": True,
        "dataset_complete": len(questions) == args.n,
        "settings": {
            **settings,
            "ks": ks,
            "top_k": max(ks),
            "deadlines_seconds": service._fallback_deadlines(),
        },
        "catalog": catalog_stats,
        "sample_books": dict(Counter(section.document_key for section in sampled)),
        "sample_disciplines": dict(Counter(section.discipline for section in sampled)),
        "question_statuses": dict(Counter(row["status"] for row in cache["questions"].values())),
        "generation_usage_cached": usage_sum([row["usage"] for row in cache["questions"].values()]),
        "summary": summarize(records, ks),
        "records": records,
        "limits": [
            "Synthetic catalog-derived questions, not student queries or human-verified relevance.",
            "Gold requires the same document and inclusive zero-based physical page range; "
            "other books and web results never count. Broad/overlapping sections can inflate recall.",
            "KB includes the unchanged production query writer, JEV, Q-GATE and window expansion.",
            "Chain uses the real post-authorization service method and "
            "deadlines; identity/grant verification is not timed and course mounts are empty.",
            "The chain uses its own KB variants. Each layer makes fresh calls; "
            "no retrieval results are shared.",
            "Layer order is seeded and shuffled per question; catalogs and production caches are "
            "warm/shared. Latencies are single observations, not a cold-start benchmark.",
            "Recall includes errors as misses. Rescue rates exclude failed KB runs; chain errors "
            "on valid KB misses count as failed rescues. "
            "actual-chain rescue excludes chain/KB errors. "
            "MRR is truncated at the requested top_k; returned result counts may be below k.",
            "Unknown usage/cost stays null; known partial sums are separate. JEV and query-writer "
            "usage are separate; writer cost is usually unavailable. No prices are guessed.",
            "Generation failures and heading-word/quotation rejections stay cached without retry; "
            "metrics use ready questions only. A partial dataset exits with status 1 after writing "
            "its results. Use another seed/output directory for a new sample.",
            "Only questions.json stores body excerpts (at most 200 characters per section). "
            "Retrieval source text, headings, prompts, responses, credentials and student data "
            "are not exported. Normal production catalog/cache side effects may occur.",
        ],
    }
    write_json(out / "results.json", report)
    external_path(out / "summary.md").write_text(markdown_report(report), encoding="utf-8")
    print(f"wrote {out / 'results.json'} and {out / 'summary.md'}")
    return 0 if report["dataset_complete"] else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", required=True)
    parser.add_argument("--n", type=int, default=40)
    parser.add_argument("--seed", type=int, default=526)
    parser.add_argument(
        "--k",
        type=int,
        nargs="+",
        default=[5, 10],
        choices=range(1, 21),
        help="additional recall cutoffs; 5 and 10 are always reported (max 20)",
    )
    parser.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "kb-vs-tree")
    args = parser.parse_args(argv)
    if args.n <= 0:
        parser.error("--n must be positive")
    # Library exception messages and debug logs can include provider payloads.
    logging.disable(logging.CRITICAL)
    try:
        external_path(args.out)
        return asyncio.run(run(args))
    except MeasurementError as exc:
        print(f"measurement failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            f"measurement failed ({type(exc).__name__}); no provider details exported",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
