"""Real-service setup for parsing, passage and figure integration tests."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Any

from deeptutor.services.rag.library_search_client import from_env
from deeptutor.services.rag.library_search_readers import (
    _library_id,
    read_document_passages,
)
from deeptutor.services.rag.pipelines.library_search.document_parsing import LibraryDocumentParser
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from tests._support.library_pipeline import FakeExpander, FakeJudge, pipeline_config
from tests._support.library_seed import seed_library


def parsing_pipeline(base: str, *, kb_name: str = "books", **options: Any) -> LibrarySearchPipeline:
    """Use the backend parser and write its output through the real service."""
    directory = Path(base) / kb_name
    directory.mkdir(parents=True, exist_ok=True)
    metadata = directory / "metadata.json"
    if not metadata.exists():
        metadata.write_text(
            json.dumps({"library_search_label": path_label(directory)}), encoding="utf-8"
        )
    return LibrarySearchPipeline(
        base,
        fts_pipeline=LibraryDocumentParser(base, **options),
        config=pipeline_config(),
        expander=FakeExpander([]),
        judge=FakeJudge(lambda _query, rows: [2.0] * len(rows)),
    )


def stored_rows(directory: Path) -> list[dict[str, Any]]:
    """Read every synthetic document through the service's public read operation."""
    from deeptutor.services.rag.library_search_readers import read_documents

    return [
        row
        for document in read_documents(directory)
        for row in read_document_passages(directory, document)
    ]


def service_status(directory: Path) -> dict[str, Any]:
    return asyncio.run(
        from_env().status(
            {"schema_version": "lib.status.v2", "library_ids": [_library_id(directory)]}
        )
    )["libraries"][0]


def replace_figures(directory: Path, document_id: str, figures: list[dict[str, Any]]) -> None:
    """Replace synthetic figure inputs while preserving the service's stored passages."""

    async def write() -> None:
        client = from_env()
        label = _library_id(directory)
        response = await client.read(
            {
                "schema_version": "lib.read.v1",
                "kind": "document_passages",
                "library_id": label,
                "document_key": document_id,
                "limit": 500,
            }
        )
        await client.add_document(
            {
                "schema_version": "lib.add_document.v1",
                "library_id": label,
                "document_key": document_id,
                "vector_enabled": False,
                "passages": [
                    {
                        **item["passage"],
                        "search_view": item["passage"].get("search_view", item["passage"]["text"]),
                    }
                    for item in response["passages"]
                ],
                "figures": figures,
            }
        )

    asyncio.run(write())


def seed_visuals(
    directory: Path,
    label: str,
    visuals: list[Any],
    *,
    front_matter: bool | None = None,
) -> dict[str, str]:
    """Publish real backend visual records and add them through the real service."""
    names = dict.fromkeys(visual.document_key for visual in visuals)
    sources = {
        name: (directory / "raw" / name).read_bytes()
        for name in names
        if (directory / "raw" / name).is_file()
    }
    documents = {
        name: {
            "text": "synthetic visual source",
            "passages": [
                {
                    "text": visual.caption or visual.page_context or "synthetic visual",
                    "source_digest": visual.source_hash,
                    "page_index": visual.page_index,
                    "page": visual.page_index + 1,
                    "block_ids": [visual.block_id],
                }
                for visual in visuals
                if visual.document_key == name
            ],
        }
        for name in names
    }
    from deeptutor.knowledge.document_registry import document_id_for_path

    if (directory / "metadata.json").exists():
        try:
            ids = {name: document_id_for_path(directory / "metadata.json", name) for name in names}
        except KeyError:
            ids = seed_library(directory, label, documents)
    else:
        ids = seed_library(directory, label, documents)
    for name, content in sources.items():
        (directory / "raw" / name).write_bytes(content)
    figures = LibrarySearchPipeline._figure_inputs(visuals, directory)

    async def write() -> None:
        client = from_env()
        for name, document_id in ids.items():
            response = await client.read(
                {
                    "schema_version": "lib.read.v1",
                    "kind": "document_passages",
                    "library_id": label,
                    "document_key": document_id,
                    "limit": 500,
                }
            )
            selected = []
            for figure in figures:
                if figure["source_document_key"] != document_id:
                    continue
                record = {
                    key: value for key, value in figure.items() if key != "source_document_key"
                }
                if front_matter is not None:
                    record["extras"]["front_matter"] = front_matter
                selected.append(record)
            await client.add_document(
                {
                    "schema_version": "lib.add_document.v1",
                    "library_id": label,
                    "document_key": document_id,
                    "vector_enabled": False,
                    "passages": [
                        {
                            **item["passage"],
                            "search_view": item["passage"].get(
                                "search_view", item["passage"]["text"]
                            ),
                        }
                        for item in response["passages"]
                    ],
                    "figures": selected,
                }
            )

    asyncio.run(write())
    return ids


class FigureLibrary:
    """Keep synthetic add-document inputs for explicit service-side replacements."""

    def __init__(self, directory: Path, label: str, chunks: dict[str, dict[str, Any]]) -> None:
        self.directory = directory
        self.label = label
        self.chunks = chunks
        self.figures: dict[str, list[dict[str, Any]]] = {}
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "metadata.json").write_text(
            json.dumps({"library_search_label": label}), encoding="utf-8"
        )

    def add_visual(
        self,
        asset_id: str,
        doc: str,
        page_index: int,
        bbox: list[float] | None,
        *,
        label: str | None = None,
        weak: bool = False,
        bound: str = "",
        sha: str | None = None,
    ) -> None:
        self.figures.setdefault(doc, []).append(
            {
                "asset_id": asset_id,
                "source_digest": f"sd-{doc}",
                "parser_signature": "sig",
                "file_name": f"{doc}.pdf",
                "block_id": f"blk-{asset_id}",
                "block_order": 1,
                "kind": "image",
                "page_index": page_index,
                "page": page_index + 1,
                "caption": f"{label} caption" if label else "",
                "page_context": "",
                "bbox": bbox,
                "figure_label_display": f"图 {label}" if label else None,
                "image_sha256": sha or f"sha-{asset_id}",
                "mime_type": "image/png",
                "size": 1,
                "labels": (
                    [
                        {
                            "kind": "figure",
                            "label_key": label,
                            "label_display": f"图 {label}",
                            "occurrence": 1,
                        }
                    ]
                    if label
                    else []
                ),
                "extras": {
                    "bound_caption": bound,
                    "weak_candidate": weak,
                    "caption_source": "",
                    "bind_side": "",
                    "bind_gap": None,
                    "bind_panel": False,
                    "bind_caption_block_id": "",
                    "front_matter": False,
                },
            }
        )

    def publish(self) -> None:
        from deeptutor.services.rag.pipelines.library_search.chunk_types import ChunkIdentity

        docs = list(dict.fromkeys(chunk["document_key"] for chunk in self.chunks.values()))
        metadata_file = self.directory / "metadata.json"
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        metadata["library_search_documents"] = {
            doc: {"document_id": doc, "path": doc} for doc in docs
        }
        metadata_file.write_text(json.dumps(metadata), encoding="utf-8")

        async def write() -> None:
            client = from_env()
            for doc in docs:
                rows = [row for row in self.chunks.values() if row["document_key"] == doc]
                await client.add_document(
                    {
                        "schema_version": "lib.add_document.v1",
                        "library_id": self.label,
                        "document_key": doc,
                        "vector_enabled": False,
                        "passages": [
                            {
                                "chunk_id": ChunkIdentity.of(row)[0],
                                "text": row["content"],
                                "search_view": row["content"],
                                "source_digest": row["source_digest"],
                                "file_name": row["file_name"],
                                "page_index": row["page_index"],
                                "page": row["page"],
                                "page_label": None,
                                "locator_kind": "page",
                                "block_ids": [],
                                "page_source": None,
                                "alignment_score": None,
                                "alignment_method": None,
                                "reference_text": "",
                                "section": None,
                                "ordinal": ordinal,
                                "metadata": {},
                            }
                            for ordinal, row in enumerate(rows)
                        ],
                        "figures": self.figures.get(doc, []),
                    }
                )

        asyncio.run(write())


def scoped_chunks(chunks: dict[str, dict[str, Any]], label: str) -> dict[str, dict[str, Any]]:
    result = deepcopy(chunks)
    for row in result.values():
        doc = row["document_key"]
        row["document_key"] = f"{label}-{doc}"
        row["source_digest"] = f"sd-{label}-{doc}"
        row["file_name"] = f"{label}-{doc}.pdf"
    return result


def path_label(directory: Path) -> str:
    return "figures-" + hashlib.sha256(str(directory).encode()).hexdigest()[:16]
