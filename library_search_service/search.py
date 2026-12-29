"""Execute backend-written recall plans without query or authorization policy."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any
import unicodedata

from library_search_service.contracts import (
    Degradation,
    PassageInput,
    RankedPassage,
    RerankRequest,
    RerankResponse,
    SearchRequest,
    SearchResponse,
)
from library_search_service.model_client import ModelClient, ModelUnavailable
from library_search_service.ranking import reciprocal_rank_fusion
from library_search_service.runner import BlockingWorkRunner
from library_search_service.storage import recall
from library_search_service.storage.index_manager import VectorIndexManager

logger = logging.getLogger(__name__)


def content_hash(text: str) -> str:
    value = unicodedata.normalize("NFKC", text)
    return hashlib.sha1("".join(value.split()).casefold().encode("utf-8", "replace")).hexdigest()


def deduplicate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = set()
    result = []
    for row in rows:
        key = (
            row["source_digest"] or row["document_key"],
            row["page_index"],
            content_hash(row["content"]),
        )
        if not row["content"].strip() or key not in seen:
            result.append(row)
            seen.add(key)
    return result


def keep(row: dict[str, Any], request: SearchRequest) -> bool:
    """Apply the same hard row filters to keywords, locator hits and dense recall."""
    key, page = row["document_key"], row["page_index"]
    if (
        (request.document_keys and key not in request.document_keys)
        or key in request.exclude_document_keys
        or (
            request.required_document_keys is not None and key not in request.required_document_keys
        )
        or row["chunk_id"] in request.exclude_chunk_ids
        or content_hash(row["content"]) in request.exclude_content_hashes
    ):
        return False
    bounded = request.page_index_start is not None or request.page_index_end is not None
    if bounded and (
        (request.page_document_key is not None and key != request.page_document_key)
        or page is None
        or (request.page_index_start is not None and page < request.page_index_start)
        or (request.page_index_end is not None and page > request.page_index_end)
    ):
        return False
    return not any(
        page is None or bounds.page_index_start <= page <= bounds.page_index_end
        for bounds in request.exclude_pages.get(key, [])
    )


def ranked_passage(row: dict[str, Any]) -> RankedPassage:
    return RankedPassage(
        library_id=row["library_id"],
        document_key=row["document_key"],
        passage=PassageInput(
            **{name: row[name] for name in PassageInput.model_fields if name != "text"},
            text=row["content"],
        ),
        visual_asset_ids=row.get("visual_asset_ids", []),
        keyword_rank=row.get("keyword_rank"),
        vector_rank=row.get("vector_rank"),
        match_score=row.get("score"),
    )


def degradation(stage: str, reason: str, label: str | None = None) -> Degradation:
    return Degradation(library_id=label, stage=stage, reason_code=reason, behavior="keyword_only")


def _log_degradation(item: Degradation, library_ids: list[str] | None = None) -> None:
    if item.library_id is not None:
        affected = [item.library_id]
    elif library_ids:
        affected = list(dict.fromkeys(library_ids))
    else:
        affected = ["<none>"]
    for library_id in affected:
        logger.warning(
            "search degraded stage=%s reason_code=%s library_id=%s",
            item.stage,
            item.reason_code,
            library_id,
        )


class SearchExecutor:
    """Own shared model admission and use the bounded runner for all stored/native work."""

    def __init__(
        self,
        manager: VectorIndexManager,
        runner: BlockingWorkRunner,
        client: ModelClient,
    ) -> None:
        self.manager, self.runner, self.client = manager, runner, client
        self.registry = manager.registry

    async def _keywords(
        self, request: SearchRequest, query: Any, label: str
    ) -> list[dict[str, Any]]:
        rows = await self.runner.run_blocking(
            recall.keyword,
            self.registry,
            label,
            query,
            request,
            query.recall_count,
        )
        return [row for row in rows if keep(row, request)][: query.recall_count]

    async def _read(self, request: SearchRequest, ids: list[str]) -> list[dict[str, Any]]:
        rows = await self.runner.run_blocking(
            recall.read_passages, self.registry, request.library_ids, ids
        )
        by_id = {row["chunk_id"]: row for row in rows if keep(row, request)}
        return [by_id[identity] for identity in ids if identity in by_id]

    async def _dense(
        self, request: SearchRequest
    ) -> tuple[list[dict[str, Any]], list[Degradation]]:
        plan = request.plan
        eligible = []
        failures = []
        for label in request.library_ids:
            enabled, model = await self.runner.run_blocking(
                recall.vector_metadata, self.registry, label
            )
            if not enabled:
                continue
            index = self.manager.get(label)
            if self.manager.service_state == "loading":
                reason = "service_loading"
            elif model is not None and model != self.client.config.embed_model:
                reason = "vector_model_mismatch"
            elif index is None:
                statuses = await self.runner.run_blocking(self.manager.statuses, [label])
                reason = statuses[0].reason_code
            else:
                eligible.append((label, index))
                continue
            failures.append(degradation("vector", reason, label))
        if not eligible:
            return [], failures
        try:
            self.client.check_available("embed")
            embedding = await self.client.embed([plan.question])
            # The original index normalizes again at its search boundary.
            from library_search_service.model_client import normalized

            embedding = normalized(embedding)
            nearest = []
            for label, (index, identities) in eligible:
                depth = min(index.ntotal, max(100, plan.vector_recall_count))
                while depth:
                    hits = (
                        await self.runner.run_blocking(self.manager.search, label, embedding, depth)
                    )[0]
                    rows = await self._read(request, [identity for identity, _ in hits])
                    rows = [
                        row for row in rows if row["vector_enabled"] and not row["vector_pending"]
                    ]
                    if len(rows) >= plan.vector_recall_count or depth == index.ntotal:
                        scores = dict(hits)
                        nearest.extend(
                            (scores[row["chunk_id"]], row)
                            for row in rows[: plan.vector_recall_count]
                        )
                        break
                    depth = min(index.ntotal, depth * 2)
            nearest.sort(key=lambda hit: -hit[0])
            return [row for _, row in nearest[: plan.vector_recall_count]], failures
        except ModelUnavailable:
            return [], [
                *failures,
                *(
                    degradation("vector", "vector_service_unavailable", label)
                    for label, _ in eligible
                ),
            ]

    async def search(self, request: SearchRequest) -> SearchResponse:
        """Recall each list, fuse, cut and rerank once; fall back to keyword order only if rerank fails."""
        plan = request.plan
        rankings, weights = [], []
        for label in request.library_ids:
            for query in plan.keyword_queries:
                rankings.append(await self._keywords(request, query, label))
                weights.append(query.weight)
        reserved = await self._read(request, plan.reserved_chunk_ids)
        rankings.append(reserved)
        weights.append(1)
        cap = plan.keyword_candidate_cap
        fts = reciprocal_rank_fusion(rankings, limit=cap, weights=weights)
        # Locator reservations must survive a keyword cap even when their single vote is weak.
        reserved_ids = {row["chunk_id"] for row in reserved}
        missing = [
            row for row in reserved if row["chunk_id"] not in {hit["chunk_id"] for hit in fts}
        ]
        if missing:
            room = max(0, cap - len(reserved))
            others = [hit for hit in fts if hit["chunk_id"] not in reserved_ids][:room]
            kept = {hit["chunk_id"] for hit in others}
            fts = [hit for hit in fts if hit["chunk_id"] in kept or hit["chunk_id"] in reserved_ids]
            fts += missing
        if plan.merge_mode == "keyword_groups":
            return await self._groups(request, fts)
        if (
            plan.backfill
            and plan.in_scope_document_keys
            and len(fts) < plan.backfill.minimum_candidates
        ):
            fts += await self._backfill(request, plan.backfill.minimum_candidates - len(fts))
        for rank, row in enumerate(fts, 1):
            row["keyword_rank"] = rank
            row["score"] = None
        degradations = []
        if plan.vector_mode == "disabled":
            nearest = []
        else:
            nearest, degradations = await self._dense(request)
        keyword_ranks = {row["chunk_id"]: row["keyword_rank"] for row in fts}
        vector_ranks = {row["chunk_id"]: rank for rank, row in enumerate(nearest, 1)}
        for row in nearest:
            if (
                plan.in_scope_document_keys is not None
                and row["document_key"] not in plan.in_scope_document_keys
            ):
                row["backfill"] = True
        fused = reciprocal_rank_fusion([fts, nearest], limit=plan.fusion_candidate_cap)
        fused.sort(key=lambda row: bool(row.get("backfill")))
        candidates = deduplicate(fused)[: plan.candidate_cap]
        try:
            self.client.check_available("rerank")
            ranked = await self.client.rerank(plan.question, candidates)
        except ModelUnavailable:
            degradations.append(degradation("rerank", "rerank_service_unavailable"))
        else:
            for row in ranked:
                row["keyword_rank"] = keyword_ranks.get(row["chunk_id"])
                row["vector_rank"] = vector_ranks.get(row["chunk_id"])
            ranked.sort(
                key=lambda row: (
                    bool(row.get("backfill")),
                    row.get("score") is None,
                    -(row.get("score") or 0)
                    * (
                        plan.secondary_weight
                        if row["document_key"] in plan.secondary_document_keys
                        else 1
                    ),
                )
            )
            fts = ranked
        # A lost vector stage still reranks keyword candidates unless reranking failed too.
        reranked = not any(item.stage == "rerank" for item in degradations)
        degradations = [
            item.model_copy(update={"behavior": "keyword_and_rerank"})
            if item.stage == "vector" and reranked
            else item
            for item in degradations
        ]
        rerank_libraries = sorted({row["library_id"] for row in candidates}) or request.library_ids
        for item in degradations:
            _log_degradation(item, rerank_libraries if item.stage == "rerank" else None)
        return SearchResponse(
            results=[ranked_passage(row) for row in deduplicate(fts)[: request.limit]],
            degradations=degradations,
        )

    async def _backfill(self, request: SearchRequest, deficit: int) -> list[dict[str, Any]]:
        in_scope = set(request.plan.in_scope_document_keys or ())
        backfill_request = request.model_copy(
            update={"exclude_document_keys": sorted(set(request.exclude_document_keys) | in_scope)}
        )
        rankings, weights = [], []
        for label in request.library_ids:
            for query in request.plan.backfill.queries:
                rows = await self._keywords(backfill_request, query, label)
                rankings.append([dict(row, backfill=True) for row in rows])
                weights.append(query.weight)
        return reciprocal_rank_fusion(rankings, limit=deficit, weights=weights)

    async def _score_batches(
        self, query: str, rows: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], bool]:
        batches = [
            [dict(row, score=None) for row in rows[start : start + 50]]
            for start in range(0, len(rows), 50)
        ]
        if not batches:
            return [], False
        try:
            self.client.check_available("rerank")
        except ModelUnavailable:
            return [row for batch in batches for row in batch], True

        async def score_one(batch: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
            try:
                return await self.client.rerank(query, batch), False
            except ModelUnavailable:
                return batch, True

        tasks = [asyncio.create_task(score_one(batch)) for batch in batches]
        done: set[asyncio.Task[tuple[list[dict[str, Any]], bool]]] = set()
        pending: set[asyncio.Task[tuple[list[dict[str, Any]], bool]]] = set(tasks)
        try:
            # Share one total deadline across all concurrent rerank batches.
            done, pending = await asyncio.wait(tasks, timeout=self.client.config.timeout)
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        ranked: list[dict[str, Any]] = []
        failed = bool(pending)
        for batch, task in zip(batches, tasks, strict=True):
            if task in done:
                items, batch_failed = task.result()
                ranked.extend(items)
                failed = failed or batch_failed
            else:
                ranked.extend(batch)
        ranked.sort(key=lambda row: (row.get("score") is None, -(row.get("score") or 0)))
        return ranked, failed

    async def _groups(self, request: SearchRequest, fts: list[dict[str, Any]]) -> SearchResponse:
        groups = {}
        for rank, row in enumerate(fts, 1):
            row["keyword_rank"] = rank
            groups.setdefault(content_hash(row["content"]), []).append(row)
        groups = dict(list(groups.items())[: request.plan.keyword_group_cap])
        matched = set(groups)
        for row in await self._read(request, request.plan.additional_chunk_ids):
            identity = content_hash(row["content"])
            if identity not in matched:
                groups.setdefault(identity, []).append(row)
        rows = [
            dict(copies[0], copies=copies, matched=identity in matched)
            for identity, copies in list(groups.items())[: request.plan.candidate_cap]
        ]
        ranked, failed = await self._score_batches(request.plan.question, rows)
        ranked = [row for row in ranked if row["score"] is not None or row["matched"]][
            : request.plan.keyword_group_cap
        ]
        expanded = [dict(copy, score=row["score"]) for row in ranked for copy in row["copies"]]
        degradations = [degradation("rerank", "rerank_service_unavailable")] if failed else []
        group_libraries = (
            sorted({copy["library_id"] for row in rows for copy in row["copies"]})
            or request.library_ids
        )
        for item in degradations:
            _log_degradation(item, group_libraries)
        return SearchResponse(
            results=[ranked_passage(row) for row in expanded[: request.limit]],
            degradations=degradations,
        )

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        """Score supplied candidates in transport batches without performing recall."""
        rows = [dict(content=hit.passage.text, original=hit) for hit in request.passages]
        ranked, failed = await self._score_batches(request.query, rows)
        item = degradation("rerank", "rerank_service_unavailable") if failed else None
        if item is not None:
            _log_degradation(item)
        return RerankResponse(
            results=[
                row["original"].model_copy(update={"match_score": row["score"]}) for row in ranked
            ],
            degradation=item,
        )
