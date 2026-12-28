"""Resolve public passage ids through the library search read contract."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from deeptutor.services.rag.library_search_client import from_env, service_migration_id


class ChunkRefReader:
    """Read the complete stored passage data needed by figure selection."""

    @classmethod
    def read(
        cls, storage_dir: Path, public_ids: Sequence[str], *, remember: bool = True
    ) -> list[dict[str, Any] | None]:
        del remember
        if not public_ids:
            return []
        directory = Path(storage_dir)
        from deeptutor.services.rag.hybrid.search import _service_library_id

        library_ref = directory.parent.name
        library_id = _service_library_id(library_ref)

        async def fetch() -> list[dict[str, Any] | None]:
            client = from_env()
            found: dict[str, dict[str, Any]] = {}
            missing: set[str] = set()
            for start in range(0, len(public_ids), 200):
                requested = [str(value) for value in public_ids[start : start + 200]]
                chunk_ids = list(
                    dict.fromkeys(
                        [
                            candidate
                            for value in requested
                            for candidate in (
                                value,
                                service_migration_id(library_ref, "passage", value),
                            )
                        ]
                    )
                )
                response = await client.read(
                    {
                        "schema_version": "lib.read.v1",
                        "kind": "passages",
                        "library_id": library_id,
                        "chunk_ids": chunk_ids,
                        "include_adjacent": False,
                        "limit": len(chunk_ids),
                    }
                )
                missing.update(requested)
                for item in response["passages"]:
                    passage = item["passage"]
                    requested_id = next(
                        (
                            value
                            for value in requested
                            if passage["chunk_id"]
                            in {value, service_migration_id(library_ref, "passage", value)}
                        ),
                        passage["chunk_id"],
                    )
                    missing.discard(requested_id)
                    found[requested_id] = {
                        "chunk_id": passage["chunk_id"],
                        "row_id": item["row_id"],
                        "file_name": passage["file_name"],
                        "title": passage["file_name"],
                        "document_key": item["document_key"],
                        "source_digest": passage["source_digest"],
                        "page": passage["page"],
                        "page_label": passage["page_label"],
                        "page_index": passage["page_index"],
                        "section": passage["section"],
                        "locator_kind": passage["locator_kind"],
                        "text": passage["text"],
                        "content": passage["text"],
                        "block_ids": passage["block_ids"],
                        "reference_text": passage["reference_text"],
                        "neighbor_of": None,
                    }
            return [found.get(str(value)) if str(value) not in missing else None for value in public_ids]

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(fetch())
        raise RuntimeError("ChunkRefReader.read cannot run inside an active event loop")


__all__ = ["ChunkRefReader"]
