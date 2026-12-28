"""Synthetic on-disk inputs for fallback catalog contracts."""

import asyncio
import json
from pathlib import Path
from typing import Any

from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry
from tests.rag_fixtures import seed_ready_library_search_version


def write_headings(cache_root: Path, headings: list[tuple[int, str]]) -> None:
    """Write parsed headings in the format the catalog actually reads."""
    folder = cache_root / "tm_blocks" / "digest" / "synthetic"
    folder.mkdir(parents=True, exist_ok=True)
    first = OcrAdapterRegistry.engine_order()[0]
    adapter = OcrAdapterRegistry.classes()[first]
    (folder / f"{adapter.name}@{adapter.version}.json").write_text(
        json.dumps(
            {
                "source": {"file_name": "book.pdf"},
                "pages": [
                    {"page_index": page, "blocks": [{"kind": "heading", "text": title}]}
                    for page, title in headings
                ],
            }
        ),
        encoding="utf-8",
    )


def catalog_fixture(root: Path) -> tuple[KnowledgeResource, Path, dict[str, Any]]:
    """Build a current cache so corruption reaches validation, not version rejection."""
    base = root / "knowledge_bases"
    version = seed_ready_library_search_version(base / "book")
    connection = storage.connect_database(storage.database_path(version))
    connection.execute("DELETE FROM chunks")
    for page in range(3):
        connection.execute(
            "INSERT INTO chunks(document_key, source_digest, file_name, page_index, "
            "page, locator_kind, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("book.pdf", "digest", "book.pdf", page, page + 1, "page", "Synthetic passage"),
        )
    connection.commit()
    connection.close()
    write_headings(root / "parse_cache", [(0, "1.1 Rebuilt from synthetic text")])
    resource = KnowledgeResource(id="admin:kb:book", name="book", base_dir=base, source="admin")
    TreeCatalogBuilder.build(resource)
    cache = version / "p1b11d_tree_catalog.json"
    return resource, cache, json.loads(cache.read_text(encoding="utf-8"))


def seed_library_text(base: Path, name: str) -> str:
    """Publish text and build its dense index through the embedding HTTP boundary."""
    from deeptutor.services.rag.hybrid.client import SiliconFlow
    from deeptutor.services.rag.hybrid.config import HybridConfig
    from deeptutor.services.rag.hybrid.index import build_index

    text = "A derivative measures the local rate of change. Synthetic cobalt example."
    version = seed_ready_library_search_version(base / name)
    meta = version / "meta.json"
    meta.write_text(
        json.dumps({**json.loads(meta.read_text()), "state": "published"}), encoding="utf-8"
    )
    raw = base / name / "raw"
    raw.mkdir(exist_ok=True)
    (raw / "notes.txt").write_text(text, encoding="utf-8")
    connection = storage.connect_database(storage.database_path(version))
    connection.execute("UPDATE chunks SET content = ?", (text,))
    connection.commit()
    connection.close()
    config = HybridConfig.from_env()
    asyncio.run(
        build_index(
            version,
            SiliconFlow(config),
            embed_url=config.embed_url,
            key_env=config.key_env,
        )
    )
    return text
