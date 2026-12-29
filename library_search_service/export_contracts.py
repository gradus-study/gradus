"""Write or verify JSON Schemas and synthetic examples for the library search service."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from pydantic.json_schema import models_json_schema

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from library_search_service.contracts import JSON_SCHEMA_DIALECT, SCHEMA_MODELS  # noqa: E402


def build_schema_documents() -> dict[str, dict[str, Any]]:
    """Build the JSON Schema documents from the service-owned Pydantic models."""
    documents = {}
    for filename, models in SCHEMA_MODELS.items():
        if len(models) == 1:
            _mapping, schema = models_json_schema(
                [(models[0], "serialization")], ref_template="#/$defs/{model}"
            )
            role = "envelope" if filename == "lib.error.v1.json" else "response"
        else:
            _mapping, schema = models_json_schema(
                [(model, "serialization") for model in models], ref_template="#/$defs/{model}"
            )
            role = None
        schema.update(
            {
                "$id": f"urn:gradus:contract:{filename.removesuffix('.json')}",
                "$schema": JSON_SCHEMA_DIALECT,
                "title": filename.removesuffix(".json"),
            }
        )
        if role:
            schema["x-roles"] = {role: models[0].__name__}
        else:
            schema["x-roles"] = {"request": models[0].__name__, "response": models[1].__name__}
        documents[filename] = schema
    return documents


def build_examples() -> dict[str, dict[str, Any]]:
    """Return representative records with synthetic identifiers and text."""
    passage = {
        "chunk_id": "chunk-synthetic-001",
        "text": "Synthetic passage about a fictional theorem.",
        "page_index": 10,
        "page": 11,
        "page_label": "11",
        "source_digest": "digest-synthetic-v1",
        "file_name": "synthetic.pdf",
        "locator_kind": "page",
        "block_ids": ["block-synthetic-001"],
        "page_source": "parsed",
        "alignment_score": 0.9,
        "alignment_method": "synthetic",
        "reference_text": "See synthetic figure 1.",
        "section": "Synthetic section",
        "ordinal": 0,
        "metadata": {},
    }
    stored = {**passage, "search_view": "Synthetic passage about a fictional theorem."}
    ranked = {
        "library_id": "library-synthetic",
        "document_key": "document-synthetic",
        "passage": passage,
        "visual_asset_ids": ["asset-synthetic-001"],
        "keyword_rank": 1,
        "vector_rank": 2,
        "match_score": 0.82,
    }
    degradation = {
        "library_id": "library-synthetic",
        "stage": "vector",
        "reason_code": "vector_index_missing",
        "behavior": "keyword_and_rerank",
    }
    examples = {
        "lib.search.v2/request.basic.json": {
            "schema_version": "lib.search.v2",
            "library_ids": ["library-synthetic"],
            "plan": {
                "question": "How does the synthetic theorem relate to the synthetic lemma?",
                "keyword_queries": [
                    {
                        "query": "synthetic theorem",
                        "lane": "language-primary",
                        "weight": 1.0,
                        "recall_count": 100,
                        "document_keys": ["document-synthetic"],
                        "document_weights": {"document-synthetic": 1.5},
                    },
                    {
                        "query": "synthetic lemma",
                        "lane": "concept-round",
                        "weight": 1.0,
                        "recall_count": 100,
                        "document_keys": ["document-synthetic"],
                        "document_weights": {"document-synthetic": 1.5},
                    },
                ],
                "vector_recall_count": 100,
                "vector_mode": "eligible_documents",
                "reserved_chunk_ids": ["chunk-synthetic-001"],
                "in_scope_document_keys": ["document-synthetic"],
                "backfill": {
                    "minimum_candidates": 100,
                    "queries": [
                        {
                            "query": "synthetic theorem",
                            "lane": "language-primary",
                            "weight": 1.0,
                            "recall_count": 100,
                            "document_keys": None,
                            "document_weights": {"document-synthetic": 1.5},
                        },
                        {
                            "query": "synthetic lemma",
                            "lane": "concept-round",
                            "weight": 1.0,
                            "recall_count": 100,
                            "document_keys": None,
                            "document_weights": {"document-synthetic": 1.5},
                        },
                    ],
                },
                "keyword_candidate_cap": 100,
                "fusion_candidate_cap": 200,
                "candidate_cap": 50,
                "secondary_document_keys": ["document-synthetic-secondary"],
                "secondary_weight": 0.8,
                "merge_mode": "hybrid",
                "keyword_group_cap": 20,
                "additional_chunk_ids": [],
            },
            "document_keys": [],
            "exclude_chunk_ids": [],
            "exclude_document_keys": [],
            "required_document_keys": None,
            "page_document_key": None,
            "exclude_pages": {},
            "exclude_content_hashes": [],
            "page_index_start": None,
            "page_index_end": None,
            "limit": 10,
        },
        "lib.search.v2/response.vector_missing.json": {
            "schema_version": "lib.search.v2",
            "results": [{**ranked, "vector_rank": None}],
            "degradations": [degradation],
        },
        "lib.rerank.v1/request.basic.json": {
            "schema_version": "lib.rerank.v1",
            "query": "synthetic theorem",
            "passages": [ranked],
        },
        "lib.rerank.v1/response.failed.json": {
            "schema_version": "lib.rerank.v1",
            "results": [{**ranked, "match_score": None}],
            "degradation": {
                "library_id": None,
                "stage": "rerank",
                "reason_code": "rerank_service_unavailable",
                "behavior": "keyword_only",
            },
        },
        "lib.add_document.v1/request.basic.json": {
            "schema_version": "lib.add_document.v1",
            "library_id": "library-synthetic",
            "vector_enabled": True,
            "document_key": "document-synthetic",
            "passages": [stored],
            "figures": [
                {
                    "asset_id": "asset-synthetic-001",
                    "caption": "Synthetic figure caption.",
                    "page_index": 10,
                    "page": 11,
                    "block_id": "block-synthetic-001",
                    "source_digest": "digest-synthetic-v1",
                    "file_name": "synthetic.pdf",
                    "parser_signature": "parser-synthetic",
                    "block_order": 0,
                    "kind": "image",
                    "page_context": "Synthetic page context.",
                    "bbox": [0.0, 0.0, 1.0, 1.0],
                    "image_sha256": "0" * 64,
                    "mime_type": "image/png",
                    "size": 100,
                    "figure_label_display": "Figure 1",
                    "labels": [
                        {
                            "kind": "figure",
                            "label_key": "1",
                            "label_display": "Figure 1",
                            "occurrence": 0,
                        }
                    ],
                    "extras": {
                        "bound_caption": "Synthetic figure caption.",
                        "caption_source": "layout",
                        "bind_side": "below",
                        "bind_gap": None,
                        "bind_panel": False,
                        "bind_caption_block_id": "caption-1",
                        "front_matter": False,
                        "weak_candidate": False,
                    },
                }
            ],
        },
        "lib.add_document.v1/response.queued.json": {
            "schema_version": "lib.add_document.v1",
            "library_id": "library-synthetic",
            "document_key": "document-synthetic",
            "passage_count": 1,
            "vector_backfill": "queued",
        },
        "lib.remove_document.v1/request.library.json": {
            "schema_version": "lib.remove_document.v1",
            "library_id": "library-synthetic",
            "document_key": None,
        },
        "lib.remove_document.v1/response.removed.json": {
            "schema_version": "lib.remove_document.v1",
            "removed": True,
            "passage_count": 1,
        },
        "lib.delete_library.v1/request.library.json": {
            "schema_version": "lib.delete_library.v1",
            "library_id": "library-synthetic",
        },
        "lib.delete_library.v1/response.deleted.json": {
            "schema_version": "lib.delete_library.v1",
            "removed": True,
            "passage_count": 1,
        },
        "lib.move_document.v1/request.basic.json": {
            "schema_version": "lib.move_document.v1",
            "document_key": "document-synthetic",
            "source_library_id": "library-synthetic",
            "target_library_id": "library-destination-synthetic",
        },
        "lib.move_document.v1/response.moved.json": {
            "schema_version": "lib.move_document.v1",
            "document_key": "document-synthetic",
            "source_library_id": "library-synthetic",
            "target_library_id": "library-destination-synthetic",
            "moved": True,
            "passage_count": 1,
        },
        "lib.rebuild.v1/request.basic.json": {
            "schema_version": "lib.rebuild.v1",
            "library_id": "library-synthetic",
        },
        "lib.rebuild.v1/response.queued.json": {
            "schema_version": "lib.rebuild.v1",
            "library_id": "library-synthetic",
            "operation_id": "operation-synthetic-001",
            "state": "queued",
        },
        "lib.status.v2/request.all.json": {
            "schema_version": "lib.status.v2",
            "library_ids": [],
        },
        "lib.status.v2/response.loading.json": {
            "schema_version": "lib.status.v2",
            "contract_versions": {
                "search": "lib.search.v2",
                "rerank": "lib.rerank.v1",
                "add_document": "lib.add_document.v1",
                "remove_document": "lib.remove_document.v1",
                "delete_library": "lib.delete_library.v1",
                "move_document": "lib.move_document.v1",
                "rebuild": "lib.rebuild.v1",
                "status": "lib.status.v2",
                "read": "lib.read.v1",
                "error": "lib.error.v1",
            },
            "service_state": "loading",
            "libraries": [
                {
                    "library_id": "library-synthetic",
                    "vector_state": "loading",
                    "reason_code": "service_loading",
                    "last_updated_at": None,
                    "clipped_ratio": None,
                    "operation_id": None,
                    "fulltext_available": True,
                    "fulltext_version": "generation-synthetic-1",
                    "fulltext_schema_version": 1,
                    "document_count": 1,
                    "vector_documents_disabled": 0,
                    "vector_documents_complete": 1,
                    "vector_documents_backfilling": 0,
                }
            ],
        },
        "lib.read.v1/request.document_passages.json": {
            "schema_version": "lib.read.v1",
            "library_id": "library-synthetic",
            "kind": "document_passages",
            "document_key": "document-synthetic",
            "start_ordinal": 0,
            "limit": 100,
            "direction": "forward",
            "section_contains": ["Exercise"],
            "text_prefix_contains": ["Exercise"],
        },
        "lib.read.v1/response.passages.json": {
            "schema_version": "lib.read.v1",
            "passages": [{"document_key": "document-synthetic", "row_id": 1, "passage": passage}],
            "visual_blocks": [],
            "document_keys": [],
            "documents": [],
            "full_text": None,
            "source_digest": "digest-synthetic-v1",
            "missing_chunk_ids": [],
            "next_start_ordinal": None,
            "next_document_key": None,
            "next_offset": None,
            "truncated": False,
        },
        "lib.read.v1/request.document_text.json": {
            "schema_version": "lib.read.v1",
            "library_id": "library-synthetic",
            "kind": "document_text",
            "document_key": "document-synthetic",
            "limit": 1,
            "max_chars": 10000,
        },
        "lib.read.v1/response.document_text.json": {
            "schema_version": "lib.read.v1",
            "passages": [],
            "visual_blocks": [],
            "document_keys": [],
            "documents": [],
            "full_text": "Synthetic complete parsed document text.",
            "source_digest": "digest-synthetic-v1",
            "missing_chunk_ids": [],
            "next_start_ordinal": None,
            "next_document_key": None,
            "next_offset": None,
            "truncated": False,
        },
        "lib.error.v1/envelope.library_not_found.json": {
            "error": {
                "code": "library_not_found",
                "message": "The requested library does not exist.",
            }
        },
        "lib.error.v1/envelope.service_loading.json": {
            "error": {
                "code": "service_loading",
                "message": "The service has not finished loading its indexes.",
            }
        },
        "lib.error.v1/envelope.vector_unavailable.json": {
            "error": {
                "code": "vector_unavailable",
                "message": "The requested vector operation is unavailable.",
            }
        },
    }
    for reason in (
        "vector_index_corrupt",
        "vector_model_mismatch",
        "vector_service_unavailable",
        "service_loading",
    ):
        examples[f"lib.search.v2/response.{reason}.json"] = {
            "schema_version": "lib.search.v2",
            "results": [{**ranked, "vector_rank": None}],
            "degradations": [{**degradation, "reason_code": reason}],
        }
    examples["lib.search.v2/response.rerank_failed.json"] = {
        "schema_version": "lib.search.v2",
        "results": [{**ranked, "vector_rank": None, "match_score": None}],
        "degradations": [examples["lib.rerank.v1/response.failed.json"]["degradation"]],
    }
    for state in ("ready", "backfilling", "disabled"):
        examples[f"lib.search.v2/response.{state}.json"] = {
            "schema_version": "lib.search.v2",
            "results": [{**ranked, "vector_rank": None if state == "disabled" else 2}],
            "degradations": [],
        }
    for state in ("ready", "backfilling"):
        examples[f"lib.search.v2/response.{state}.json"]["results"].append(
            {
                **ranked,
                "passage": {
                    **passage,
                    "chunk_id": "chunk-synthetic-002",
                    "ordinal": 1,
                    "block_ids": ["block-synthetic-002"],
                    "reference_text": "",
                },
                "visual_asset_ids": [],
                "keyword_rank": 2,
                "vector_rank": None,
                "match_score": 0.7,
            }
        )
    examples["lib.status.v2/response.disabled.json"] = {
        **examples["lib.status.v2/response.loading.json"],
        "service_state": "ready",
        "libraries": [
            {
                **examples["lib.status.v2/response.loading.json"]["libraries"][0],
                "vector_state": "disabled",
                "reason_code": "none",
                "vector_documents_disabled": 1,
                "vector_documents_complete": 0,
            }
        ],
    }
    examples["lib.add_document.v1/request.keyword.json"] = {
        **examples["lib.add_document.v1/request.basic.json"],
        "vector_enabled": False,
    }
    examples["lib.add_document.v1/response.keyword.json"] = {
        **examples["lib.add_document.v1/response.queued.json"],
        "vector_backfill": "not_applicable",
    }
    for kind, fields in {
        "passages": {"chunk_ids": ["chunk-synthetic-001"], "include_adjacent": True},
        "documents": {"after_document_key": None},
        "visual_blocks": {
            "document_keys": ["document-synthetic"],
            "labels": [{"kind": "figure", "label_key": "1"}],
            "exclude_front_matter": True,
        },
    }.items():
        examples[f"lib.read.v1/request.{kind}.json"] = {
            "schema_version": "lib.read.v1",
            "library_id": "library-synthetic",
            "kind": kind,
            "limit": 100,
            **fields,
        }
    examples["lib.read.v1/response.visual_blocks.json"] = {
        **examples["lib.read.v1/response.document_text.json"],
        "full_text": None,
        "source_digest": None,
        "visual_blocks": [
            {
                "document_key": "document-synthetic",
                "visual": examples["lib.add_document.v1/request.basic.json"]["figures"][0],
            }
        ],
    }
    examples["lib.read.v1/response.documents.json"] = {
        **examples["lib.read.v1/response.document_text.json"],
        "full_text": None,
        "source_digest": None,
        "document_keys": ["document-synthetic"],
        "documents": [
            {
                "document_key": "document-synthetic",
                "versions": [
                    {
                        "source_digest": "digest-synthetic-v1",
                        "passage_count": 12,
                    }
                ],
            }
        ],
    }
    own = examples["lib.search.v2/request.basic.json"]
    examples["lib.search.v2/request.own.json"] = {
        **own,
        "plan": {
            **own["plan"],
            "keyword_queries": [
                {
                    "query": "synthetic theorem",
                    "lane": "language-primary",
                    "weight": 1.0,
                    "recall_count": 100,
                    "document_keys": None,
                    "document_weights": {},
                }
            ],
            "reserved_chunk_ids": [],
            "in_scope_document_keys": None,
            "backfill": None,
            "vector_mode": "disabled",
            "candidate_cap": 300,
            "secondary_document_keys": [],
            "secondary_weight": 1.0,
            "merge_mode": "keyword_groups",
            "additional_chunk_ids": ["chunk-synthetic-002"],
        },
    }
    return examples


def render(value: Any) -> str:
    """Render stable, human-readable JSON."""
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when generated files differ")
    args = parser.parse_args()
    files = {
        **{name: render(schema) for name, schema in build_schema_documents().items()},
        **{f"examples/{name}": render(example) for name, example in build_examples().items()},
    }
    target = ROOT / "contracts"
    drift: list[str] = []
    for name, text in files.items():
        path = target / name
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                drift.append(name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    stale = [
        path
        for path in (target / "examples").glob("lib.*.v*/*.json")
        if f"examples/{path.parent.name}/{path.name}" not in files
    ]
    if args.check:
        drift.extend(path.relative_to(target).as_posix() for path in stale)
    else:
        for path in stale:
            path.unlink()
    if drift:
        print("library search contract drift: " + ", ".join(sorted(drift)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
