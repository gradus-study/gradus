"""Existing query-plan and locator inputs to KB FTS recall, without JEV evaluation."""

import asyncio
from pathlib import Path
from typing import Any

from deeptutor.services.rag.pipelines.library_search.concept_rounds import ConceptVariants
from deeptutor.services.rag.pipelines.library_search.figure_locator import (
    figure_locator_labels,
    figure_locator_rows,
    merge_reserved,
)
from deeptutor.services.rag.pipelines.library_search.position import (
    load_exercise_rows,
    parse_position,
    position_matches,
)
from deeptutor.services.rag.pipelines.library_search.query_expander import (
    CONCEPT_COMPARE_INTENTS,
    NEED_MORE_INTENTS,
    ConceptPlan,
    decompose_concepts,
)


async def concept_plan(
    pipeline: Any, query: str, intent: Any, config: Any, writers: Any
) -> ConceptPlan:
    if intent is None:
        return ConceptPlan("skipped")
    if intent.intent_id in NEED_MORE_INTENTS:
        return ConceptPlan(
            "used", (query,), {query: ConceptVariants.need_more(query, intent.required_types)}
        )
    client = pipeline._concept_client_for(writers)
    if client is None or (
        config.concept_decompose_scope != "all" and intent.intent_id not in CONCEPT_COMPARE_INTENTS
    ):
        return ConceptPlan("skipped")
    # Use the same model/output cap as the existing decomposition call.
    from deeptutor.services.llm.client import LLMClient

    limit = "max_tokens" if isinstance(client, LLMClient) else "max_output_tokens"
    return await decompose_concepts(
        query,
        intent=intent,
        llm_client=client,
        timeout_seconds=config.query_timeout_seconds,
        complete_kwargs={"model": config.query_model, limit: 1000},
    )


async def plan_hits(plan: ConceptPlan, executor: Any) -> list[list[dict[str, Any]]]:
    lists = []
    for concept in plan.concepts:
        queries = list(plan.queries.get(concept, ()))[:5]
        queries.extend(form.format(c=concept) for form in ConceptVariants.definition_forms(concept))
        for query in dict.fromkeys(queries):
            lists.append(await executor.execute(query))
    return lists


def matched_concepts(plan: ConceptPlan, row: dict[str, Any]) -> tuple[str, ...]:
    """Report literal concept/alias matches; broad OR-query hits do not imply coverage."""
    text = " ".join(str(row.get("content") or "").casefold().split())
    return tuple(
        concept
        for concept in plan.concepts
        if any(
            phrase and phrase in text
            for value in (concept, *plan.queries.get(concept, ()))
            if (phrase := " ".join(str(value).casefold().split()))
        )
    )


async def locator_hits(
    pipeline: Any,
    directory: Path,
    query: str,
    document_keys: list[str] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any] | None]:
    ref = parse_position(query)
    position = []
    if ref is not None:
        rows = await asyncio.to_thread(
            load_exercise_rows,
            directory,
            document_keys=document_keys,
        )
        position = [
            dict(pipeline._as_candidate(row, "position"), _position_method=method)
            for row, method in sorted(
                position_matches(rows, ref), key=lambda item: item[1] == "exercise_section"
            )[: pipeline.POSITION_RESERVED_MAX]
        ]
    labels = figure_locator_labels(query)
    figures = []
    if labels:
        rows = await asyncio.to_thread(
            figure_locator_rows,
            directory,
            labels,
            document_keys=document_keys,
        )
        figures = [pipeline._as_candidate(row, "figure_locator") for row in rows]
    merged = merge_reserved(
        position,
        figures,
        limit=pipeline.POSITION_RESERVED_MAX,
        preferred_documents=document_keys,
    )
    return (
        merged,
        {"labels": list(labels), "chunk_ids": [row["chunk_id"] for row in figures]},
        {
            "chunk_ids": [row["chunk_id"] for row in position],
            "method": {row["chunk_id"]: row["_position_method"] for row in position},
        }
        if ref
        else None,
    )


async def book_languages(
    pipeline: Any, directory: Path, document_keys: list[str] | None
) -> tuple[str, ...]:
    if not document_keys:
        return ()
    from deeptutor.services.rag.pipelines.library_search.document_language import (
        DocumentLanguageCache,
    )

    cache = pipeline._document_languages.setdefault(str(directory), DocumentLanguageCache())

    from deeptutor.services.rag.hybrid.search import _service_library_id
    from deeptutor.services.rag.library_search_client import from_env, service_migration_id

    async def read() -> tuple[str, ...]:
        client = from_env()
        library_id = _service_library_id(Path(directory).parent.name)
        library_ref = Path(directory).parent.name
        languages = []
        for key in document_keys:
            contents = []
            cursor = None
            digest = None
            while True:
                response = await client.read(
                    {
                        "schema_version": "lib.read.v1",
                        "kind": "document_passages",
                        "library_id": library_id,
                        "document_key": service_migration_id(library_ref, "document", key),
                        "source_digest": digest,
                        "start_ordinal": cursor,
                        "limit": 500,
                    }
                )
                digest = response["source_digest"]
                contents.extend(item["passage"]["text"] for item in response["passages"])
                if not response["truncated"]:
                    break
                cursor = response["next_start_ordinal"] + 1
            languages.append(
                cache.resolve(
                    key,
                    digest,
                    lambda contents=contents: contents,
                )
            )
        return tuple(dict.fromkeys(value for value in languages if value in {"zh", "en"}))

    return await read()
