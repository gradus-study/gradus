"""Queued OCR writes and retry routes against the separate search service."""

from __future__ import annotations

import asyncio
import hashlib
import json

from fastapi import FastAPI
import httpx
import pytest

from deeptutor.access.knowledge import account_kb_manager
from deeptutor.api.routers import ocr_queue, ocr_review
from deeptutor.knowledge.document_registry import (
    document_id_for_path,
    document_registry,
    ensure_library_label,
)
from deeptutor.services.ocr_incremental import engines, service
from deeptutor.services.ocr_incremental.cloud_http import OvisHttpTransport
from deeptutor.services.ocr_incremental.queue import IncrementalQueue
from deeptutor.services.ocr_incremental.review import ReviewStore
from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner
from deeptutor.services.ocr_incremental.steps import ProductionSteps, bind_event_loop
from deeptutor.services.rag.library_search_client import from_env
from tests._support.clock import SimClock
from tests._support.libraries import create_library
from tests._support.recognized_books import blank_pdf
from tests.services.ocr_incremental.test_ovis_http_transport import (
    _book_payload,
    _FakeOvisServer,
    _job_envelope,
)


@pytest.fixture
def queued_book(tmp_path, explicit_account, library_search, reset_ocr_service, monkeypatch):
    manager = account_kb_manager()
    create_library(manager, "recognized")
    manager.config["knowledge_bases"]["recognized"].update(
        rag_provider="library_search", parse_policy="cache_only", ocr_mode="modal_batch"
    )
    manager._save_config()
    metadata = manager.base_dir / "recognized" / "metadata.json"
    source = tmp_path / "scanned.pdf"
    source.write_bytes(blank_pdf(2))
    clock = SimClock(0)
    review = ReviewStore(tmp_path / "review.json", clock=clock)
    state = {"passes": 0}

    def model(method, path, headers, fields, files, server):
        if method == "POST" and path == "/v1/jobs":
            state["passes"] += 1
            digest = hashlib.sha256(files[0]).hexdigest()
            first = state["passes"] == 1
            book = _book_payload(digest, 2 if first else 1, [1] if first else [])
            for page in book["ocr_pages"]["pages"]:
                page["elements"][0]["content"] = (
                    "orchid initial passage" if first else "cobalt recovered passage"
                )
            if first:
                book["ocr_pages"]["pages"][1]["elements"] = []
            state.update(book=book, digest=digest)
            return 202, {
                "job_id": "synthetic-job",
                "estimate_usd": 0.01,
                "worst_case_usd": 0.02,
                "books": [{"sha256": digest, "page_count": book["page_count"]}],
            }
        if method == "GET" and path == "/v1/jobs/synthetic-job":
            return 200, _job_envelope(
                "synthetic-job",
                "succeeded",
                [
                    {
                        "sha256": state["digest"],
                        "state": "done",
                        "failed_page_indexes": state["book"]["status"]["failed_page_indexes"],
                    }
                ],
            )
        if method == "GET" and path == f"/v1/jobs/synthetic-job/books/{state['digest']}":
            return 200, state["book"]
        raise AssertionError(f"Unexpected model request: {method} {path}")

    with _FakeOvisServer(model) as server:
        engine = engines.ModalOvisEngine(
            engines.ModalConfig(service_url=server.url, token="synthetic-token", timeout_s=20),
            transport=OvisHttpTransport(base_url=server.url, poll_s=0),
        )
        runner = IncrementalBatchRunner(
            [engine, engines.ManualEngine()],
            kb_base=manager.base_dir,
            work_root=tmp_path / "work",
            steps=ProductionSteps().step_set(),
            review=review,
        )
        queue = IncrementalQueue(tmp_path / "queue", clock=clock, runner=runner)
        monkeypatch.setattr(service, "_queue", queue)
        monkeypatch.setattr(service, "_review", review)
        scope = ocr_queue.resolve_queue_scope("account:kb:recognized", write=True)
        row = queue.enqueue(
            scope.key,
            source,
            base_dir=scope.base_dir,
            kb_ref=scope.name,
            owner=scope.owner,
            owner_role=explicit_account.role,
        )
        yield queue, runner, row, clock, metadata, state
    bind_event_loop(None)


async def search(metadata, query):
    result = await from_env().search(
        {
            "schema_version": "lib.search.v1",
            "library_ids": [ensure_library_label(metadata)],
            "plan": {
                "question": query,
                "keyword_queries": [{"query": query, "lane": "test", "recall_count": 20}],
                "candidate_cap": 20,
            },
            "limit": 20,
        }
    )
    return result["results"]


async def complete(queued_book):
    queue, runner, row, clock, metadata, state = queued_book
    bind_event_loop(asyncio.get_running_loop())
    clock.set(60)
    assert await asyncio.to_thread(queue.tick)
    completed = queue.status(row.file_id)
    assert completed.state == "ingested", completed.error
    assert completed.gap_pages == [1]
    found = await search(metadata, "orchid")
    document_id = document_id_for_path(metadata, "scanned.pdf")
    assert [(hit["document_key"], hit["passage"]["text"]) for hit in found] == [
        (document_id, "orchid initial passage")
    ]
    assert set(document_registry(metadata)) == {document_id}
    return document_id


@pytest.mark.asyncio
async def test_review_retry_replaces_queued_ocr_under_the_stored_id(queued_book):
    queue, runner, row, clock, metadata, state = queued_book
    document_id = await complete(queued_book)
    app = FastAPI()
    app.include_router(ocr_review.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            f"/knowledge-bases/account:kb:recognized/ocr-review/{row.file_id}/pages/1",
            json={"action": "retry"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "retry_queued"
    assert await asyncio.to_thread(runner.run_retries) == {row.file_id: None}
    assert state["passes"] == 2
    assert document_id_for_path(metadata, "scanned.pdf") == document_id
    assert set(document_registry(metadata)) == {document_id}
    original = await search(metadata, "orchid")
    recovered = await search(metadata, "cobalt")
    assert [(hit["document_key"], hit["passage"]["text"]) for hit in original] == [
        (document_id, "orchid initial passage")
    ]
    assert [
        (hit["document_key"], hit["passage"]["text"], hit["passage"]["page_index"])
        for hit in recovered
    ] == [(document_id, "cobalt recovered passage", 1)]


@pytest.mark.asyncio
async def test_failed_queue_delete_removes_service_document_and_registry(queued_book):
    queue, runner, row, clock, metadata, state = queued_book
    await complete(queued_book)
    # A persisted failure after placement must remove the already indexed document too.
    queue_file = queue.state_dir / "queue.json"
    payload = json.loads(queue_file.read_text())
    payload["files"][0].update(state="failed_or_manual", error="synthetic interrupted completion")
    queue_file.write_text(json.dumps(payload))
    app = FastAPI()
    app.include_router(ocr_queue.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.delete(
            f"/knowledge-bases/account:kb:recognized/ocr-queue/{row.file_id}"
        )
    assert response.status_code == 200, response.text
    assert response.json()["index_removed"] is True
    assert response.json()["raw_removed"] is True
    assert not (metadata.parent / "raw" / "scanned.pdf").exists()
    assert document_registry(metadata) == {}
    assert queue.list_files() == []
    assert await search(metadata, "orchid") == []
