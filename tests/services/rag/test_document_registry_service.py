from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from deeptutor.knowledge.document_registry import (
    document_registry,
    move_library_document,
    register_library_document,
    remove_library_document,
)
from deeptutor.services.rag.library_search_client import LibrarySearchClient
from scripts.migrate.backfill_library_registry import backfill_registry, restore_registry


@pytest.mark.asyncio
async def test_registered_document_id_is_used_by_real_service_across_path_move(
    library_search_service, tmp_path
) -> None:
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"library_search_label": "registry-library"}), encoding="utf-8")
    label, document_id = register_library_document(metadata, "old.md")
    client = LibrarySearchClient(library_search_service.url, library_search_service.token)
    await client.add_document(
        {
            "schema_version": "lib.add_document.v1",
            "library_id": label,
            "document_key": document_id,
            "vector_enabled": False,
            "figures": [],
            "passages": [
                {
                    "chunk_id": "00000000-0000-4000-8000-000000000007",
                    "text": "A synthetic passage about registry behavior.",
                    "search_view": "A synthetic passage about registry behavior.",
                    "page_index": 0,
                    "source_digest": "synthetic-digest",
                    "file_name": "old.md",
                    "page": 1,
                    "page_label": "1",
                    "locator_kind": "page",
                    "block_ids": [],
                    "page_source": "parsed",
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "",
                    "section": None,
                    "ordinal": 0,
                    "metadata": {},
                }
            ],
        }
    )
    move_library_document(metadata, document_id, "nested/new.md")
    response = await client.search(
        {
            "schema_version": "lib.search.v2",
            "library_ids": [label],
            "plan": {
                "question": "registry behavior",
                "keyword_queries": [
                    {
                        "query": "registry behavior",
                        "lane": "test",
                        "recall_count": 5,
                        "document_keys": [document_id],
                        "document_weights": {},
                    }
                ],
                "vector_mode": "disabled",
                "candidate_cap": 5,
            },
            "document_keys": [document_id],
            "exclude_chunk_ids": [],
            "exclude_document_keys": [],
            "exclude_content_hashes": [],
            "exclude_pages": {},
            "limit": 5,
        }
    )
    hit = next(row for row in response["results"] if row["document_key"] == document_id)
    assert document_registry(metadata)[hit["document_key"]]["path"] == "nested/new.md"
    await client.remove_document(
        {
            "schema_version": "lib.remove_document.v1",
            "library_id": label,
            "document_key": document_id,
        }
    )
    remove_library_document(metadata, document_id)
    assert document_id not in document_registry(metadata)


def test_move_library_document_rejects_destination_collision(tmp_path) -> None:
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"library_search_label": "registry-library"}), encoding="utf-8")
    _, first_id = register_library_document(metadata, "first.md")
    _, second_id = register_library_document(metadata, "second.md")

    with pytest.raises(ValueError, match="already registered"):
        move_library_document(metadata, first_id, "second.md")

    registry = document_registry(metadata)
    assert registry[first_id]["path"] == "first.md"
    assert registry[second_id]["path"] == "second.md"


@pytest.mark.asyncio
async def test_backfilled_import_and_new_upload_both_resolve_search_hits(
    library_search_service, tmp_path
) -> None:
    label = "backfill-integration"
    metadata = tmp_path / "metadata.json"
    original = b'{"purpose":"textbook","custom":"kept"}'
    metadata.write_bytes(original)
    client = LibrarySearchClient(library_search_service.url, library_search_service.token)
    old_document_key = "raw/old-import-name.pdf"
    imported_id = "imported-document"
    imported_chunk = "00000000-0000-4000-8000-000000000101"
    await client.add_document(
        {
            "schema_version": "lib.add_document.v1",
            "library_id": label,
            "document_key": imported_id,
            "vector_enabled": False,
            "figures": [],
            "passages": [
                {
                    "chunk_id": imported_chunk,
                    "text": "Synthetic imported passage about registry lookup.",
                    "search_view": "Synthetic imported passage about registry lookup.",
                    "page_index": 0,
                    "source_digest": "imported-digest",
                    "file_name": "imported.pdf",
                    "page": 1,
                    "page_label": "1",
                    "locator_kind": "page",
                    "block_ids": [],
                    "page_source": "parsed",
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "",
                    "section": None,
                    "ordinal": 0,
                    "metadata": {},
                }
            ],
        }
    )
    store_root = Path(library_search_service.environment["LIBRARY_SEARCH_DATA_DIR"])
    with sqlite3.connect(store_root / "service-row-ids.sqlite3") as connection:
        connection.execute(
            """CREATE TABLE library_id_map (
                   library_label TEXT NOT NULL,
                   entity_kind TEXT NOT NULL,
                   old_id TEXT NOT NULL,
                   new_id TEXT NOT NULL
               )"""
        )
        connection.execute(
            "INSERT INTO library_id_map VALUES (?, 'document', ?, ?)",
            (label, old_document_key, imported_id),
        )
    preview = backfill_registry(
        store_root,
        label,
        metadata,
        dry_run=True,
    )
    assert preview["documents"] == 1
    assert metadata.read_bytes() == original
    backfill_registry(
        store_root,
        label,
        metadata,
        dry_run=False,
    )
    imported_bytes = metadata.read_bytes()
    backfill_registry(
        store_root,
        label,
        metadata,
        dry_run=False,
    )
    assert metadata.read_bytes() == imported_bytes

    imported_registry = document_registry(metadata)
    assert imported_registry[imported_id]["path"] == "raw/old-import-name.pdf"
    new_label, uploaded_id = register_library_document(metadata, "new-upload.pdf")
    assert new_label == label
    assert uploaded_id != imported_id
    await client.add_document(
        {
            "schema_version": "lib.add_document.v1",
            "library_id": label,
            "document_key": uploaded_id,
            "vector_enabled": False,
            "figures": [],
            "passages": [
                {
                    "chunk_id": "00000000-0000-4000-8000-000000000102",
                    "text": "Synthetic newly uploaded passage about registry lookup.",
                    "search_view": "Synthetic newly uploaded passage about registry lookup.",
                    "page_index": 0,
                    "source_digest": "uploaded-digest",
                    "file_name": "new-upload.pdf",
                    "page": 1,
                    "page_label": "1",
                    "locator_kind": "page",
                    "block_ids": [],
                    "page_source": "parsed",
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "",
                    "section": None,
                    "ordinal": 0,
                    "metadata": {},
                }
            ],
        }
    )
    response = await client.search(
        {
            "schema_version": "lib.search.v2",
            "library_ids": [label],
            "plan": {
                "question": "registry lookup",
                "keyword_queries": [
                    {
                        "query": "registry lookup",
                        "lane": "test",
                        "recall_count": 5,
                        "document_keys": None,
                        "document_weights": {},
                    }
                ],
                "vector_mode": "disabled",
                "candidate_cap": 5,
            },
            "exclude_chunk_ids": [],
            "exclude_document_keys": [],
            "exclude_content_hashes": [],
            "exclude_pages": {},
            "limit": 5,
        }
    )
    resolved = {
        document_registry(metadata)[row["document_key"]]["path"] for row in response["results"]
    }
    assert resolved == {"raw/old-import-name.pdf", "new-upload.pdf"}
    restore_registry(metadata)
    assert metadata.read_bytes() == original


def test_document_registry_rejects_invalid_paths_and_metadata(tmp_path: Path) -> None:
    from deeptutor.knowledge.document_registry import (
        document_id_for_path,
        ensure_library_label,
    )

    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({}), encoding="utf-8")

    with pytest.raises(ValueError, match="relative to its library"):
        register_library_document(metadata, "/abs/path.md")
    with pytest.raises(ValueError, match="relative to its library"):
        register_library_document(metadata, "../escape.md")
    with pytest.raises(ValueError, match="run the library migration"):
        register_library_document(metadata, "valid.md")
    with pytest.raises(ValueError, match="run the library migration"):
        ensure_library_label(metadata)

    metadata.write_text(
        json.dumps({"library_search_label": "lib", "library_search_documents": ["bad"]}),
        encoding="utf-8",
    )
    assert document_registry(metadata) == {}
    with pytest.raises(ValueError, match="registry is invalid"):
        register_library_document(metadata, "valid.md")
    with pytest.raises(ValueError, match="registry is invalid"):
        move_library_document(metadata, "doc-1", "moved.md")

    metadata.write_text(
        json.dumps(
            {
                "library_search_label": "lib",
                "library_search_documents": {"a.md": {"document_id": 123, "path": "a.md"}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="document id is invalid"):
        register_library_document(metadata, "a.md")
    with pytest.raises(KeyError, match="missing from the library registry"):
        move_library_document(metadata, "missing-id", "b.md")
    with pytest.raises(KeyError, match="missing from the library registry"):
        document_id_for_path(metadata, "missing.md")


def test_ensure_document_ids_and_path_lookup_without_library_label(tmp_path) -> None:
    from deeptutor.knowledge.document_registry import (
        document_path_for_id,
        ensure_document_ids,
    )

    metadata = tmp_path / "metadata.json"
    with pytest.raises(KeyError, match="missing from the library registry"):
        document_path_for_id(metadata, "missing")

    first = ensure_document_ids(metadata, ["a/first.pdf"])["a/first.pdf"]
    assert ensure_document_ids(metadata, ["a/first.pdf"])["a/first.pdf"] == first
    assert document_path_for_id(metadata, first) == "a/first.pdf"

    mapping = ensure_document_ids(metadata, ["a/first.pdf", "b/second.pdf"])
    assert mapping["a/first.pdf"] == first
    assert mapping["b/second.pdf"] != first
    assert ensure_document_ids(metadata, []) == {}

    move_library_document(metadata, first, "renamed/moved.pdf")
    assert document_path_for_id(metadata, first) == "renamed/moved.pdf"

    with pytest.raises(KeyError, match="missing from the library registry"):
        document_path_for_id(metadata, "unknown-id")

    metadata.write_text(
        json.dumps({"library_search_documents": {"bad.pdf": {"document_id": "d1", "path": ""}}}),
        encoding="utf-8",
    )
    with pytest.raises(KeyError, match="missing from the library registry"):
        document_path_for_id(metadata, "d1")

    metadata.write_text(
        json.dumps({"library_search_documents": {"x.pdf": {"document_id": 123, "path": "x.pdf"}}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="document id is invalid"):
        ensure_document_ids(metadata, ["x.pdf"])

    metadata.write_text(json.dumps({"library_search_documents": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="registry is invalid"):
        ensure_document_ids(metadata, ["x.pdf"])


def test_async_document_operation_lock_cancellation_does_not_leak(tmp_path) -> None:
    import asyncio
    import threading

    from deeptutor.knowledge.document_registry import (
        async_document_operation_lock,
        document_operation_lock,
    )

    metadata = tmp_path / "metadata.json"

    async def exercise() -> None:
        first_entered = asyncio.Event()
        release_first = asyncio.Event()
        waiter_started = asyncio.Event()
        third_entered = False

        async def first_holder() -> None:
            async with async_document_operation_lock(metadata):
                first_entered.set()
                await release_first.wait()

        async def cancelled_waiter() -> None:
            waiter_started.set()
            async with async_document_operation_lock(metadata):
                pass

        task_first = asyncio.create_task(first_holder())
        await first_entered.wait()

        task_waiter = asyncio.create_task(cancelled_waiter())
        await waiter_started.wait()
        await asyncio.sleep(0)
        task_waiter.cancel()
        # Must return promptly even while first_holder still owns the lock.
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task_waiter, timeout=1)

        release_first.set()
        await task_first

        async with async_document_operation_lock(metadata):
            third_entered = True
        assert third_entered

        # Cancelling while a deferred event is pending keeps the lock held
        # until that in-flight worker event is set.
        in_flight = threading.Event()
        started = asyncio.Event()
        other_entered = threading.Event()

        async def cancelling_owner() -> None:
            async with async_document_operation_lock(metadata) as defer_release:
                defer_release(in_flight)
                started.set()
                await asyncio.Event().wait()

        owner_task = asyncio.create_task(cancelling_owner())
        await started.wait()
        owner_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(owner_task, timeout=1)

        def compete() -> None:
            with document_operation_lock(metadata):
                other_entered.set()

        competitor = threading.Thread(target=compete)
        competitor.start()
        assert not other_entered.wait(timeout=0.05)
        in_flight.set()
        assert other_entered.wait(timeout=5)
        competitor.join(timeout=5)

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_async_document_operation_lock_does_not_starve_executor(tmp_path) -> None:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from deeptutor.knowledge.document_registry import async_document_operation_lock

    metadata = tmp_path / "metadata.json"

    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        with ThreadPoolExecutor(max_workers=1) as pool:
            loop.set_default_executor(pool)
            first_entered = asyncio.Event()
            release_first = asyncio.Event()
            waiter_entered = asyncio.Event()

            async def first_holder() -> None:
                async with async_document_operation_lock(metadata):
                    first_entered.set()
                    await release_first.wait()

            async def second_waiter() -> None:
                async with async_document_operation_lock(metadata):
                    waiter_entered.set()

            t1 = asyncio.create_task(first_holder())
            await first_entered.wait()
            t2 = asyncio.create_task(second_waiter())
            await asyncio.sleep(0)

            # Single-worker executor must remain completely free while t2 waits.
            value = await asyncio.wait_for(asyncio.to_thread(lambda: 42), timeout=1)
            assert value == 42

            release_first.set()
            await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2)
            assert waiter_entered.is_set()

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
