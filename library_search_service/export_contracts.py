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
        "page": "11",
        "section": "Synthetic section",
        "ordinal": 0,
        "metadata": {"kind": "theorem"},
    }
    ranked = {
        "library_id": "library-synthetic",
        "document_key": "document-synthetic",
        "passage": passage,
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
    return {
        "lib.search.v1/request.basic.json": {
            "schema_version": "lib.search.v1",
            "library_ids": ["library-synthetic"],
            "query": "synthetic theorem",
            "document_keys": [],
            "exclude_chunk_ids": [],
            "page_index_start": None,
            "page_index_end": None,
            "limit": 10,
        },
        "lib.search.v1/response.vector_missing.json": {
            "schema_version": "lib.search.v1",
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
                "library_id": "library-synthetic",
                "stage": "rerank",
                "reason_code": "rerank_service_unavailable",
                "behavior": "keyword_only",
            },
        },
        "lib.add_document.v1/request.basic.json": {
            "schema_version": "lib.add_document.v1",
            "library_id": "library-synthetic",
            "document_key": "document-synthetic",
            "passages": [passage],
            "figures": [
                {
                    "asset_id": "asset-synthetic-001",
                    "chunk_id": "chunk-synthetic-001",
                    "caption": "Synthetic figure caption.",
                    "page_index": 10,
                    "page": "11",
                    "block_id": "block-synthetic-001",
                    "block_text": "Synthetic diagram block.",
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
        "lib.status.v1/request.all.json": {
            "schema_version": "lib.status.v1",
            "library_ids": [],
        },
        "lib.status.v1/response.loading.json": {
            "schema_version": "lib.status.v1",
            "contract_versions": {
                "search": "lib.search.v1",
                "rerank": "lib.rerank.v1",
                "add_document": "lib.add_document.v1",
                "remove_document": "lib.remove_document.v1",
                "rebuild": "lib.rebuild.v1",
                "status": "lib.status.v1",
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
                }
            ],
        },
        "lib.read.v1/request.document_passages.json": {
            "schema_version": "lib.read.v1",
            "library_id": "library-synthetic",
            "kind": "document_passages",
            "chunk_ids": [],
            "document_key": "document-synthetic",
            "start_ordinal": 0,
            "limit": 100,
            "include_adjacent": False,
        },
        "lib.read.v1/response.passages.json": {
            "schema_version": "lib.read.v1",
            "passages": [{"document_key": "document-synthetic", "passage": passage}],
            "visual_blocks": [],
            "document_keys": [],
            "full_text": None,
        },
        "lib.read.v1/request.document_text.json": {
            "schema_version": "lib.read.v1",
            "library_id": "library-synthetic",
            "kind": "document_text",
            "chunk_ids": [],
            "document_key": "document-synthetic",
            "start_ordinal": None,
            "limit": 1,
            "include_adjacent": False,
        },
        "lib.read.v1/response.document_text.json": {
            "schema_version": "lib.read.v1",
            "passages": [],
            "visual_blocks": [],
            "document_keys": [],
            "full_text": "Synthetic complete parsed document text.",
        },
        "lib.error.v1/envelope.library_not_found.json": {
            "error": {"code": "library_not_found", "message": "The requested library does not exist."}
        },
        "lib.error.v1/envelope.permission_denied.json": {
            "error": {"code": "permission_denied", "message": "The caller cannot access this library."}
        },
        "lib.error.v1/envelope.service_loading.json": {
            "error": {"code": "service_loading", "message": "The service has not finished loading its indexes."}
        },
        "lib.error.v1/envelope.vector_unavailable.json": {
            "error": {"code": "vector_unavailable", "message": "The requested vector operation is unavailable."}
        },
    }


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
