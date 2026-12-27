"""Synthetic published FTS indexes for provider-neutral lifecycle tests."""

import json
from pathlib import Path


def seed_ready_fts(storage_dir: Path) -> None:
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    target = Path(storage_dir)
    target.mkdir(parents=True, exist_ok=True)
    db = storage.database_path(target)
    if db.exists():
        return
    connection = storage.LocatorSchema.create(db)
    connection.execute(
        "INSERT INTO chunks(document_key, source_digest, file_name, page_index, "
        "page, locator_kind, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("notes.txt", "a" * 64, "notes.txt", 0, 1, "page", "test content"),
    )
    connection.commit()
    connection.close()
    storage.LocatorSchema.write_metadata(target)


def seed_ready_library_search_version(kb_dir: Path, *, version: int = 1) -> Path:
    """Create a published LibrarySearch version discoverable by current KB probes."""
    version_dir = Path(kb_dir) / f"version-{version}"
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / "meta.json").write_text(
        json.dumps(
            {
                "provider": "library_search",
                "signature": "library_search",
                "version": version_dir.name,
            }
        ),
        encoding="utf-8",
    )
    seed_ready_fts(version_dir)
    return version_dir
