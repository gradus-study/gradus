"""HTTP acceptance tests for durable writes and incremental vector updates."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys

import httpx
import pytest
import pytest_asyncio

from library_search_service.app import app
from library_search_service.storage.library import LibraryRegistry
from library_search_service.storage.tokenizer import tokenize
from tests.library_search_service.test_app import _passage

pytestmark = [pytest.mark.no_account, pytest.mark.asyncio]
HEADERS = {"Authorization": "Bearer synthetic-service-token"}


class Models:
    """Expose a local provider with explicit admission and release barriers."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []
        self.entered: asyncio.Queue[None] = asyncio.Queue()
        self.release = asyncio.Event()
        self.release.set()
        self.failure = False

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            header = await reader.readuntil(b"\r\n\r\n")
            length = int(
                next(
                    line.split(b":", 1)[1]
                    for line in header.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                )
            )
            payload = json.loads(await reader.readexactly(length))
            if "input" in payload:
                texts = payload["input"]
                if texts != ["query"]:
                    self.batches.append(texts)
                    self.entered.put_nowait(None)
                    await self.release.wait()
                result = {
                    "data": [
                        {
                            "index": index,
                            "embedding": [
                                (value + 1) / 256
                                for value in hashlib.shake_256(text.encode()).digest(1024)
                            ],
                        }
                        for index, text in enumerate(texts)
                    ]
                }
            else:
                result = {
                    "results": [
                        {"index": index, "relevance_score": 0.8}
                        for index in range(len(payload["documents"]))
                    ]
                }
            body = json.dumps(result).encode()
            status = b"400 Bad Request" if self.failure else b"200 OK"
            writer.write(
                b"HTTP/1.1 "
                + status
                + b"\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


@pytest_asyncio.fixture
async def provider(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    models = Models()
    server = await asyncio.start_server(models.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    configuration = {
        "LIBRARY_SEARCH_TOKEN": "synthetic-service-token",
        "LIBRARY_SEARCH_DATA_DIR": str(tmp_path),
        "LIBRARY_SEARCH_EMBED_URL": f"http://127.0.0.1:{port}/embed",
        "LIBRARY_SEARCH_RERANK_URL": f"http://127.0.0.1:{port}/rerank",
        "LIBRARY_SEARCH_EMBED_MODEL": "synthetic",
        "LIBRARY_SEARCH_API_KEY_ENV": "",
        "LIBRARY_SEARCH_ATTEMPTS": "1",
    }
    for key, value in configuration.items():
        monkeypatch.setenv(key, value)
    try:
        yield models, configuration
    finally:
        models.release.set()
        server.close()
        await server.wait_closed()


@pytest_asyncio.fixture
async def writes(provider):
    models, _ = provider
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://service.test",
            headers=HEADERS,
        ) as client:
            try:
                yield client, models
            finally:
                models.release.set()


async def add(client, document, text=None, *, label="shared", enabled=True, chunk=None):
    response = await client.post(
        "/internal/lib/add_document",
        json={
            "schema_version": "lib.add_document.v1",
            "library_id": label,
            "document_key": document,
            "vector_enabled": enabled,
            "passages": [_passage(chunk or document, text or f"passage {document}")],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def search(client, label="shared"):
    response = await client.post(
        "/internal/lib/search",
        json={
            "schema_version": "lib.search.v2",
            "library_ids": [label],
            "limit": 100,
            "plan": {
                "question": "query",
                "keyword_queries": [{"query": "passage", "lane": "synthetic", "recall_count": 100}],
                "vector_recall_count": 100,
                "candidate_cap": 100,
            },
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def delete_library(client, label):
    return await client.post(
        "/internal/lib/libraries/delete",
        json={"schema_version": "lib.delete_library.v1", "library_id": label},
    )


def vector_rows(root: Path, label="shared"):
    store = LibraryRegistry(root).open(label, create=False, read_only=True)
    try:
        return [
            tuple(row)
            for row in store.connection.execute(
                "SELECT chunk_id, code FROM library_vectors ORDER BY row_id"
            )
        ]
    finally:
        store.close()


async def test_writes_during_backfill_run_once_more_without_another_call(writes, tmp_path):
    client, models = writes
    models.release.clear()
    try:
        await add(client, "first")
        await asyncio.wait_for(models.entered.get(), 3)
        responses = await asyncio.gather(*(add(client, f"next-{index}") for index in range(3)))
        assert all(row["vector_backfill"] == "queued" for row in responses)
        assert models.batches == [["passage first"]]
    finally:
        models.release.set()
    await asyncio.wait_for(app.state.backfill.close(), 5)
    assert len(models.batches) == 2
    assert sorted(models.batches[1]) == [f"passage next-{index}" for index in range(3)]
    assert {row[0] for row in vector_rows(tmp_path)} == {"first", "next-0", "next-1", "next-2"}
    result = await search(client)
    assert result["degradations"] == []
    assert all(row["vector_rank"] is not None for row in result["results"])


async def test_add_replace_remove_and_move_keep_other_vectors_searchable(writes, tmp_path):
    client, models = writes
    await add(client, "old")
    await app.state.backfill.close()
    old_code = vector_rows(tmp_path)[0][1]
    models.release.clear()
    try:
        await add(client, "new")
        await asyncio.wait_for(models.entered.get(), 3)
        result = await search(client)
        by_id = {row["document_key"]: row for row in result["results"]}
        assert result["degradations"] == []
        assert by_id["old"]["vector_rank"] == 1
        assert by_id["new"]["vector_rank"] is None
        assert all(row["match_score"] == 0.8 for row in by_id.values())
    finally:
        models.release.set()
    await app.state.backfill.close()
    assert dict(vector_rows(tmp_path))["old"] == old_code
    assert all(row["vector_rank"] for row in (await search(client))["results"])

    moved = await client.post(
        "/internal/lib/move_document",
        json={
            "schema_version": "lib.move_document.v1",
            "source_library_id": "shared",
            "target_library_id": "target",
            "document_key": "new",
        },
    )
    assert moved.status_code == 200, moved.text
    for label, expected in (("shared", ["old"]), ("target", ["new"])):
        result = await search(client, label)
        assert result["degradations"] == []
        assert [row["document_key"] for row in result["results"]] == expected
        assert result["results"][0]["vector_rank"] == 1

    await add(client, "keep")
    await app.state.backfill.close()
    removed = await client.post(
        "/internal/lib/remove_document",
        json={
            "schema_version": "lib.remove_document.v1",
            "library_id": "shared",
            "document_key": "old",
        },
    )
    assert removed.json()["removed"] is True
    assert [row[0] for row in vector_rows(tmp_path)] == ["keep"]
    result = await search(client)
    assert result["degradations"] == []
    assert [row["document_key"] for row in result["results"]] == ["keep"]
    assert result["results"][0]["vector_rank"] == 1

    models.release.clear()
    try:
        await add(client, "keep", "passage replacement")
        assert vector_rows(tmp_path) == []
        result = await search(client)
        assert result["degradations"] == []
        assert result["results"][0]["passage"]["text"] == "passage replacement"
        assert result["results"][0]["vector_rank"] is None
    finally:
        models.release.set()
    await app.state.backfill.close()
    assert (await search(client))["results"][0]["vector_rank"] == 1


async def test_duplicate_chunk_id_returns_operation_conflict(writes):
    client, _ = writes
    await add(client, "first", label="shared", chunk="globally-used-chunk")
    response = await client.post(
        "/internal/lib/add_document",
        json={
            "schema_version": "lib.add_document.v1",
            "library_id": "shared",
            "document_key": "second",
            "vector_enabled": False,
            "passages": [_passage("globally-used-chunk", "another passage")],
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "operation_conflict"


async def test_search_uses_backend_search_view_and_returns_original_text(writes, tmp_path):
    client, _ = writes
    original = "共形映射由 mathcal 专题定义。"
    view = "共形映射由 专题目录标题 定义。"
    passage = _passage("cjk-passage", original)
    passage["search_view"] = view
    response = await client.post(
        "/internal/lib/add_document",
        json={
            "schema_version": "lib.add_document.v1",
            "library_id": "shared",
            "document_key": "cjk-document",
            "vector_enabled": False,
            "passages": [passage],
        },
    )
    assert response.status_code == 200, response.text

    async def query(value):
        result = await client.post(
            "/internal/lib/search",
            json={
                "schema_version": "lib.search.v2",
                "library_ids": ["shared"],
                "limit": 10,
                "plan": {
                    "question": value,
                    "keyword_queries": [{"query": value, "lane": "synthetic", "recall_count": 10}],
                    "vector_mode": "disabled",
                    "candidate_cap": 10,
                },
            },
            headers=HEADERS,
        )
        assert result.status_code == 200, result.text
        return result.json()["results"]

    cjk_results = await query("共形映射")
    assert [row["passage"]["text"] for row in cjk_results] == [original]
    assert [row["passage"]["text"] for row in await query("专题目录标题")] == [original]
    assert await query("mathcal") == []

    store = LibraryRegistry(tmp_path).open("shared", create=False, read_only=True)
    try:
        stored = store.connection.execute(
            """SELECT c.content, c.search_view, f.search_text
               FROM chunks AS c JOIN chunks_fts AS f ON f.rowid=c.id
               WHERE c.document_key='cjk-document'"""
        ).fetchone()
        assert tuple(stored) == (original, view, " ".join(tokenize(view)))
    finally:
        store.close()


async def test_written_search_views_match_backend_tokenizer_outputs(writes, tmp_path):
    client, _ = writes
    samples = [
        ("chunk-cjk", "共形映射 定理", "共形映射 定理"),
        ("chunk-mixed", "矩阵 A-matrices mixed", "矩阵 A-matrices mixed"),
        ("chunk-latex", r"公式 \mathcal{V} 与 矩阵", r"公式 \mathcal{V} 与 矩阵"),
        ("chunk-section", "第三章 线性代数", "第三章 线性代数"),
    ]
    expected_fts = [
        "共形 形映 映射 定理",
        "矩阵 a-matrices mixed",
        "公式 mathcal v 与 矩阵",
        "第三 三章 线性 性代 代数",
    ]
    passages = []
    for chunk_id, text, search_view in samples:
        passage = _passage(chunk_id, text)
        passage["search_view"] = search_view
        passages.append(passage)
    response = await client.post(
        "/internal/lib/add_document",
        json={
            "schema_version": "lib.add_document.v1",
            "library_id": "shared",
            "document_key": "tokenizer-document",
            "vector_enabled": False,
            "passages": passages,
        },
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text

    store = LibraryRegistry(tmp_path).open("shared", create=False, read_only=True)
    try:
        rows = store.connection.execute(
            """SELECT c.content, c.search_view, f.search_text
               FROM chunks AS c JOIN chunks_fts AS f ON f.rowid=c.id
               WHERE c.document_key='tokenizer-document' ORDER BY c.id"""
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            (text, search_view, expected)
            for (_chunk_id, text, search_view), expected in zip(samples, expected_fts)
        ]
    finally:
        store.close()


async def test_remove_maximum_internal_id_then_add_never_recalls_deleted_vector(writes, tmp_path):
    client, _ = writes
    await add(client, "keep")
    await add(client, "maximum")
    await app.state.backfill.close()
    old_rows = dict(vector_rows(tmp_path))
    removed = await client.post(
        "/internal/lib/remove_document",
        json={
            "schema_version": "lib.remove_document.v1",
            "library_id": "shared",
            "document_key": "maximum",
        },
    )
    assert removed.json()["passage_count"] == 1
    assert "maximum" not in dict(vector_rows(tmp_path))
    await add(client, "replacement", enabled=False)
    await app.state.backfill.close()
    store = LibraryRegistry(tmp_path).open("shared", create=False, read_only=True)
    try:
        assert (
            store.connection.execute(
                "SELECT internal_chunk_id FROM library_passages WHERE chunk_id='replacement'"
            ).fetchone()[0]
            == 2
        )
    finally:
        store.close()
    result = await search(client)
    rows = {row["document_key"]: row for row in result["results"]}
    assert set(rows) == {"keep", "replacement"}
    assert rows["replacement"]["vector_rank"] is None
    assert rows["keep"]["vector_rank"] == 1
    assert dict(vector_rows(tmp_path)) == {"keep": old_rows["keep"]}


async def test_failed_backfill_warns_and_next_write_retries_pending(writes, tmp_path, caplog):
    client, models = writes
    models.failure = True
    assert (await add(client, "pending"))["vector_backfill"] == "queued"
    await app.state.backfill.close()
    assert vector_rows(tmp_path) == []
    assert "Vector backfill failed for library shared: ModelUnavailable" in caplog.text
    models.failure = False
    await add(client, "keyword", enabled=False)
    await app.state.backfill.close()
    assert models.batches == [["passage pending"], ["passage pending"]]
    assert [row[0] for row in vector_rows(tmp_path)] == ["pending"]


async def test_corrupt_quantizer_does_not_reject_fulltext_write(writes, tmp_path, caplog):
    client, _ = writes
    store = LibraryRegistry(tmp_path).open("shared")
    try:
        store.connection.execute(
            """INSERT INTO library_vector_parameters
               (singleton, dimensions, model_id, centroid, minima, ranges)
               VALUES (1, 1024, 'synthetic', ?, X'00', ?)""",
            (bytes(4096), bytes(4096)),
        )
    finally:
        store.close()
    assert (await add(client, "pending"))["passage_count"] == 1
    await app.state.backfill.close()
    assert "Vector backfill failed for library shared: ValueError" in caplog.text
    response = await client.post(
        "/internal/lib/status",
        json={"schema_version": "lib.status.v2", "library_ids": ["shared"]},
    )
    library = response.json()["libraries"][0]
    assert library["document_count"] == 1
    assert library["vector_state"] == "corrupt"
    assert library["reason_code"] == "vector_index_corrupt"
    assert library["vector_documents_backfilling"] == 1
    assert vector_rows(tmp_path) == []
    result = await search(client)
    assert [row["passage"]["text"] for row in result["results"]] == ["passage pending"]


async def test_vector_storage_failure_keeps_old_recall_and_retries_next_write(
    writes, tmp_path, caplog
):
    client, _ = writes
    await add(client, "old")
    await app.state.backfill.close()
    old_code = dict(vector_rows(tmp_path))["old"]
    store = LibraryRegistry(tmp_path).open("shared")
    try:
        store.connection.execute(
            """CREATE TRIGGER reject_vector BEFORE INSERT ON library_vectors
               BEGIN SELECT RAISE(FAIL, 'synthetic storage failure'); END"""
        )
    finally:
        store.close()
    assert (await add(client, "pending"))["passage_count"] == 1
    await app.state.backfill.close()
    assert "Vector backfill failed for library shared: RuntimeError" in caplog.text
    result = await search(client)
    rows = {row["document_key"]: row for row in result["results"]}
    assert result["degradations"] == []
    assert rows["old"]["vector_rank"] == 1
    assert rows["pending"]["vector_rank"] is None
    store = LibraryRegistry(tmp_path).open("shared")
    try:
        store.connection.execute("DROP TRIGGER reject_vector")
    finally:
        store.close()
    await add(client, "retry", enabled=False)
    await app.state.backfill.close()
    assert set(dict(vector_rows(tmp_path))) == {"old", "pending"}
    assert dict(vector_rows(tmp_path))["old"] == old_code
    rows = {row["document_key"]: row for row in (await search(client))["results"]}
    assert rows["pending"]["vector_rank"] is not None
    assert rows["retry"]["vector_rank"] is None


@pytest.mark.parametrize("operation", ["remove", "replace"])
async def test_write_supersedes_blocked_embedding_snapshot(writes, tmp_path, operation):
    client, models = writes
    models.release.clear()
    try:
        await add(client, "changing")
        await asyncio.wait_for(models.entered.get(), 3)
        if operation == "remove":
            response = await client.post(
                "/internal/lib/remove_document",
                json={
                    "schema_version": "lib.remove_document.v1",
                    "library_id": "shared",
                    "document_key": "changing",
                },
            )
            assert response.json()["removed"] is True
        else:
            await add(client, "changing", "passage changed")
    finally:
        models.release.set()
    await asyncio.wait_for(app.state.backfill.close(), 5)
    result = await search(client)
    if operation == "remove":
        assert result["results"] == []
        assert vector_rows(tmp_path) == []
    else:
        assert result["degradations"] == []
        assert result["results"][0]["passage"]["text"] == "passage changed"
        assert result["results"][0]["vector_rank"] == 1
        assert models.batches == [["passage changing"], ["passage changed"]]


async def test_move_into_existing_quantizer_backfills_only_moved_passage(writes, tmp_path):
    client, models = writes
    await add(client, "source", label="source")
    await app.state.backfill.close()
    await add(client, "target", label="target")
    await app.state.backfill.close()
    target_code = dict(vector_rows(tmp_path, "target"))["target"]
    models.release.clear()
    try:
        response = await client.post(
            "/internal/lib/move_document",
            json={
                "schema_version": "lib.move_document.v1",
                "source_library_id": "source",
                "target_library_id": "target",
                "document_key": "source",
            },
        )
        assert response.status_code == 200, response.text
        result = await search(client, "target")
        rows = {row["document_key"]: row for row in result["results"]}
        assert result["degradations"] == []
        assert rows["target"]["vector_rank"] == 1
        assert rows["source"]["vector_rank"] is None
        assert (await search(client, "source"))["results"] == []
    finally:
        models.release.set()
    await app.state.backfill.close()
    result = await search(client, "target")
    assert all(row["vector_rank"] for row in result["results"])
    assert dict(vector_rows(tmp_path, "target"))["target"] == target_code
    assert models.batches == [["passage source"], ["passage target"], ["passage source"]]


async def test_remove_all_keeps_empty_label_and_deletes_fulltext_vectors_and_figures(
    writes, tmp_path
):
    client, _ = writes
    example = Path("contracts/examples/lib.add_document.v1/request.basic.json")
    payload = json.loads(example.read_text())
    payload["library_id"] = "shared"
    response = await client.post("/internal/lib/add_document", json=payload)
    assert response.status_code == 200, response.text
    await app.state.backfill.close()
    store = LibraryRegistry(tmp_path).open("shared", create=False, read_only=True)
    try:
        for table in ("visual_blocks", "visual_extras", "visual_labels", "library_vectors"):
            assert store.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
    finally:
        store.close()
    response = await client.post(
        "/internal/lib/remove_document",
        json={
            "schema_version": "lib.remove_document.v1",
            "library_id": "shared",
            "document_key": None,
        },
    )
    assert response.json() == {
        "schema_version": "lib.remove_document.v1",
        "removed": True,
        "passage_count": 1,
    }
    response = await client.post(
        "/internal/lib/remove_document",
        json={
            "schema_version": "lib.remove_document.v1",
            "library_id": "shared",
            "document_key": None,
        },
    )
    assert response.json()["removed"] is False
    store = LibraryRegistry(tmp_path).open("shared", create=False, read_only=True)
    try:
        for table in (
            "chunks",
            "chunks_fts",
            "library_documents",
            "library_passages",
            "library_vectors",
            "visual_blocks",
            "visual_extras",
            "visual_labels",
        ):
            assert store.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    finally:
        store.close()
    assert (await search(client))["results"] == []


async def test_remove_imported_document_deletes_visual_rows_under_legacy_key(writes, tmp_path):
    client, _ = writes
    legacy_key = "legacy-doc-key"
    service_key = "service-doc-key"
    store = LibraryRegistry(tmp_path).open("shared")
    try:
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, 0)",
                (service_key,),
            )
            connection.execute(
                """INSERT INTO chunks(
                    id, document_key, source_digest, file_name, page_index, page,
                    page_label, section, locator_kind, content, search_view, block_ids,
                    page_source, alignment_score, alignment_method, reference_text
                ) VALUES (1, ?, 'digest-1', 'legacy.pdf', 0, 1, '1', NULL, 'page',
                          'legacy content', 'legacy content', '[]', NULL, NULL, NULL, '')""",
                (legacy_key,),
            )
            connection.execute(
                "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (1, ?, ?)",
                ("legacy content", legacy_key),
            )
            connection.execute(
                """INSERT INTO library_passages(
                    chunk_id, internal_chunk_id, document_key, row_id,
                    content_fingerprint, vector_pending
                ) VALUES ('legacy-chunk', 1, ?, 1, 'fp-1', 0)""",
                (service_key,),
            )
            connection.execute(
                """INSERT INTO visual_blocks(
                    asset_id, document_key, source_digest, parser_signature, file_name,
                    block_id, block_order, kind, page_index, page, caption, page_context,
                    bbox_json, figure_label_display, image_sha256, mime_type, size
                ) VALUES ('asset-1', ?, 'digest-1', 'sig-1', 'legacy.pdf',
                          'b-1', 0, 'image', 0, 1, 'cap', '', NULL, 'Fig 1', 'sha', 'image/png', 10)""",
                (legacy_key,),
            )
            connection.execute(
                """INSERT INTO visual_extras(asset_id, document_key)
                   VALUES ('asset-1', ?)""",
                (legacy_key,),
            )
            connection.execute(
                """INSERT INTO visual_labels(
                    document_key, source_digest, asset_id, block_id, kind, label_key,
                    label_display, occurrence
                ) VALUES (?, 'digest-1', 'asset-1', 'b-1', 'figure', '1', 'Fig 1', 1)""",
                (legacy_key,),
            )
    finally:
        store.close()

    response = await client.post(
        "/internal/lib/remove_document",
        json={
            "schema_version": "lib.remove_document.v1",
            "library_id": "shared",
            "document_key": service_key,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["removed"] is True

    store = LibraryRegistry(tmp_path).open("shared", create=False, read_only=True)
    try:
        for table in ("chunks", "chunks_fts", "library_documents", "library_passages"):
            assert store.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        for table in ("visual_blocks", "visual_extras", "visual_labels"):
            assert store.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, (
                f"orphan row left in {table}"
            )
    finally:
        store.close()


async def test_delete_library_route_removes_store_and_returns_missing_on_search(writes, tmp_path):
    client, _ = writes
    await add(client, "route-delete-document", label="route-delete", enabled=False)
    deleted = await delete_library(client, "route-delete")
    assert deleted.status_code == 200
    assert deleted.json() == {
        "schema_version": "lib.delete_library.v1",
        "removed": True,
        "passage_count": 1,
    }
    assert not (tmp_path / "route-delete.sqlite3").exists()
    missing = await client.post(
        "/internal/lib/search",
        json={
            "schema_version": "lib.search.v2",
            "library_ids": ["route-delete"],
            "limit": 10,
            "plan": {
                "question": "query",
                "keyword_queries": [{"query": "passage", "lane": "synthetic"}],
            },
        },
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "library_not_found"


async def test_fresh_service_library_has_chunks_and_visual_indexes(tmp_path):
    store = LibraryRegistry(tmp_path).open("indexed")
    try:
        indexes = {
            str(row[0]): (str(row[1]), str(row[2]))
            for row in store.connection.execute(
                "SELECT name, tbl_name, sql FROM sqlite_master "
                "WHERE type='index' AND sql IS NOT NULL"
            )
        }
        assert "chunks_document_key" in indexes
        assert indexes["chunks_document_key"][0] == "chunks"
        assert "visual_blocks_page" in indexes
        assert indexes["visual_blocks_page"][0] == "visual_blocks"
        assert "visual_blocks_block" in indexes
        assert indexes["visual_blocks_block"][0] == "visual_blocks"
        assert "visual_extras_document" in indexes
        assert indexes["visual_extras_document"][0] == "visual_extras"
        assert "visual_labels_lookup" in indexes
        assert indexes["visual_labels_lookup"][0] == "visual_labels"
    finally:
        store.close()


async def test_add_without_search_view_is_rejected_and_stores_nothing(writes):
    client, _ = writes
    passage = _passage("no-view", "共形映射")
    del passage["search_view"]
    response = await client.post(
        "/internal/lib/add_document",
        json={
            "schema_version": "lib.add_document.v1",
            "library_id": "shared",
            "document_key": "no-view-document",
            "vector_enabled": False,
            "passages": [passage],
        },
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "bad_request"
    status = await client.post(
        "/internal/lib/status",
        json={"schema_version": "lib.status.v2", "library_ids": ["shared"]},
    )
    assert status.status_code == 200, status.text
    assert status.json()["libraries"][0]["document_count"] == 0


@pytest.mark.parametrize("operation", ["add_document", "remove_document", "move_document"])
async def test_write_routes_require_bearer_and_validate_version(writes, operation):
    client, _ = writes
    path = f"/internal/lib/{operation}"
    unauthorized = await client.post(path, json={}, headers={"Authorization": "Bearer invalid"})
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "unauthorized"
    invalid = await client.post(path, json={"schema_version": "lib.unknown.v0"})
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "unsupported_schema_version"


@pytest.mark.parametrize("operation", ["add", "remove", "move"])
async def test_unlisted_document_route_aliases_are_absent(writes, operation):
    client, _ = writes
    response = await client.post(f"/internal/lib/documents/{operation}", json={})
    assert response.status_code == 404


@asynccontextmanager
async def process_client(configuration):
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    environment = {
        **configuration,
        "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""),
        "PATH": os.defpath,
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "uvicorn",
        "library_search_service.app:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", headers=HEADERS, trust_env=False
        ) as client:
            async with asyncio.timeout(15):
                while True:
                    assert process.returncode is None
                    try:
                        response = await client.post(
                            "/internal/lib/status",
                            json={"schema_version": "lib.status.v2", "library_ids": []},
                        )
                        if (
                            response.status_code == 200
                            and response.json()["service_state"] == "ready"
                        ):
                            break
                    except httpx.TransportError:
                        pass
            yield client, process
    finally:
        if process.returncode is None:
            process.kill()
        await process.communicate()


async def test_process_exit_during_backfill_resumes_consistent_text_and_vectors(provider, tmp_path):
    models, configuration = provider
    models.release.clear()
    async with process_client(configuration) as (client, process):
        await add(client, "durable")
        await asyncio.wait_for(models.entered.get(), 5)
        assert vector_rows(tmp_path) == []
        process.kill()
        await process.wait()
    models.release.set()
    async with process_client(configuration) as (client, _):
        async with asyncio.timeout(15):
            while True:
                response = await client.post(
                    "/internal/lib/status",
                    json={"schema_version": "lib.status.v2", "library_ids": []},
                )
                library = response.json()["libraries"][0]
                if library["vector_documents_complete"] == 1:
                    result = await search(client)
                    if result["results"] and result["results"][0]["vector_rank"] == 1:
                        break
        assert result["degradations"] == []
        assert result["results"][0]["passage"]["text"] == "passage durable"
        assert [row[0] for row in vector_rows(tmp_path)] == ["durable"]
        assert models.batches == [["passage durable"], ["passage durable"]]


async def test_process_delete_library_removes_vectors_and_preserves_other_library(
    provider, tmp_path
):
    _models, configuration = provider
    target_path = tmp_path / "registered-target" / "library.sqlite3"
    target_path.parent.mkdir()
    catalog_path = tmp_path / "service-row-ids.sqlite3"
    catalog = sqlite3.connect(catalog_path)
    try:
        catalog.execute(
            "CREATE TABLE library_locations (label TEXT PRIMARY KEY, path TEXT NOT NULL)"
        )
        catalog.execute("INSERT INTO library_locations VALUES (?, ?)", ("target", str(target_path)))
        catalog.commit()
    finally:
        catalog.close()
    async with process_client(configuration) as (client, _):
        await add(client, "target-document", label="target")
        await add(client, "other-document", label="other")
        async with asyncio.timeout(5):
            while True:
                status = await client.post(
                    "/internal/lib/status",
                    json={"schema_version": "lib.status.v2", "library_ids": ["target", "other"]},
                )
                states = {row["library_id"]: row for row in status.json()["libraries"]}
                if (
                    states["target"]["vector_documents_complete"] == 1
                    and states["other"]["vector_documents_complete"] == 1
                ):
                    break
        before = await search(client, "other")
        assert before["results"][0]["passage"]["chunk_id"] == "other-document"
        assert (
            await client.post(
                "/internal/lib/status",
                json={"schema_version": "lib.status.v2", "library_ids": ["target"]},
            )
        ).json()["libraries"][0]["vector_documents_complete"] == 1

        deleted = await delete_library(client, "target")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {
            "schema_version": "lib.delete_library.v1",
            "removed": True,
            "passage_count": 1,
        }
        missing = await client.post(
            "/internal/lib/search",
            json={
                "schema_version": "lib.search.v2",
                "library_ids": ["target"],
                "limit": 10,
                "plan": {
                    "question": "query",
                    "keyword_queries": [{"query": "passage", "lane": "synthetic"}],
                },
            },
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "library_not_found"
        assert not target_path.exists()
        assert (await search(client, "other")) == before
        repeated = await delete_library(client, "target")
        assert repeated.status_code == 200
        assert repeated.json()["removed"] is False
        assert repeated.json()["passage_count"] == 0
        connection = sqlite3.connect(catalog_path)
        try:
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='library_locations'"
            ).fetchone():
                assert (
                    connection.execute(
                        "SELECT 1 FROM library_locations WHERE label='target'"
                    ).fetchone()
                    is None
                )
        finally:
            connection.close()


async def test_process_backfill_skips_library_deleted_during_embedding(provider):
    models, configuration = provider
    library_path = Path(configuration["LIBRARY_SEARCH_DATA_DIR"]) / "deleting.sqlite3"
    models.release.clear()
    try:
        async with process_client(configuration) as (client, _):
            await add(client, "deleted-during-backfill", label="deleting")
            await asyncio.wait_for(models.entered.get(), 5)
            deleted = await delete_library(client, "deleting")
            assert deleted.status_code == 200
            assert deleted.json()["removed"] is True
            models.release.set()
            response = await client.post(
                "/internal/lib/search",
                json={
                    "schema_version": "lib.search.v2",
                    "library_ids": ["deleting"],
                    "limit": 10,
                    "plan": {
                        "question": "query",
                        "keyword_queries": [{"query": "passage", "lane": "synthetic"}],
                    },
                },
            )
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "library_not_found"
    finally:
        models.release.set()
    assert not library_path.exists()


async def test_process_delete_empty_library_and_persists_across_restart(provider, tmp_path):
    _models, configuration = provider
    async with process_client(configuration) as (client, _):
        await add(client, "empty-after-remove", label="empty")
        removed = await client.post(
            "/internal/lib/remove_document",
            json={
                "schema_version": "lib.remove_document.v1",
                "library_id": "empty",
                "document_key": None,
            },
        )
        assert removed.status_code == 200
        deleted = await delete_library(client, "empty")
        assert deleted.status_code == 200
        assert deleted.json()["removed"] is True
        assert deleted.json()["passage_count"] == 0
    async with process_client(configuration) as (client, _):
        absent = await client.post(
            "/internal/lib/search",
            json={
                "schema_version": "lib.search.v2",
                "library_ids": ["empty"],
                "limit": 10,
                "plan": {
                    "question": "query",
                    "keyword_queries": [{"query": "passage", "lane": "synthetic"}],
                },
            },
        )
        assert absent.status_code == 404
        assert absent.json()["error"]["code"] == "library_not_found"
