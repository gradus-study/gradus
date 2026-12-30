"""Live acceptance tests for the library search service boundary."""

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import httpx
import pytest

from deeptutor.knowledge.document_registry import document_registry
from deeptutor.services.rag.library_search_client import LibrarySearchClient
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from tests._support.library_pipeline import build_pipeline
from tests.adapters.test_tm_retrieval_search_v5_runtime import harness as harness
from tests.adapters.test_tm_retrieval_search_v5_runtime import post_asgi
from tests.contracts.helpers import CONTRACTS, errors


def test_service_503_is_unavailable_without_web_fallback(
    harness, tmp_path, monkeypatch, library_search
):
    pipeline, _, _ = build_pipeline(tmp_path, ["complex.pdf"], kb_name="kb-a")
    harness.service._searcher = pipeline

    real_service = library_search.url.rstrip("/")
    searches = []

    class UnavailableHandler(BaseHTTPRequestHandler):
        """The search itself is unavailable; the other calls reach the real service."""

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.endswith("/search"):
                searches.append(self.path)
                self.send_response(503)
                self.end_headers()
                return
            forwarded = httpx.post(
                real_service + self.path,
                content=body,
                headers={
                    "Authorization": self.headers["Authorization"],
                    "Content-Type": "application/json",
                },
                trust_env=False,
            )
            self.send_response(forwarded.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(forwarded.content)

        def log_message(self, *_args):
            pass

    service = ThreadingHTTPServer(("127.0.0.1", 0), UnavailableHandler)
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv(
            "LIBRARY_SEARCH_SERVICE_URL",
            f"http://127.0.0.1:{service.server_port}",
        )
        response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    finally:
        service.shutdown()
        service.server_close()
        thread.join(timeout=5)
    assert searches
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"], payload["sources"]) == (
        "unavailable",
        "search_failed",
        [],
    )
    assert "Text search unavailable: search_failed" in " ".join(payload["notes"])
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
    harness.web.assert_not_awaited()


@pytest.mark.asyncio
async def test_pipeline_search_keeps_visual_asset_id_only_on_passage_with_figure(
    library_search, tmp_path
):
    kb_dir = tmp_path / "knowledge_bases" / "synthetic-book"
    kb_dir.mkdir(parents=True)
    metadata = kb_dir / "metadata.json"
    metadata.write_text(
        json.dumps({"library_search_label": "synthetic-figures"}),
        encoding="utf-8",
    )
    source = kb_dir / "raw" / "synthetic-book.md"
    source.parent.mkdir()
    source.write_text(
        "Triangles have three sides and a synthetic figure.\n"
        "Squares have four sides in a synthetic passage.\n",
        encoding="utf-8",
    )
    pipeline = LibrarySearchPipeline(str(tmp_path / "knowledge_bases"))
    await pipeline.add_documents("synthetic-book", [str(source)])
    document_key = next(iter(document_registry(metadata)))
    client = LibrarySearchClient(library_search.url, library_search.token)
    await client.add_document(
        {
            "schema_version": "lib.add_document.v1",
            "library_id": "synthetic-figures",
            "document_key": document_key,
            "vector_enabled": False,
            "figures": [
                {
                    "asset_id": "asset-synthetic-figure",
                    "bbox": [0, 0, 1, 1],
                    "block_id": "figure-block",
                    "block_order": 1,
                    "caption": "Synthetic figure caption.",
                    "figure_label_display": "Figure 1",
                    "file_name": "synthetic-book.md",
                    "image_sha256": "synthetic-image-sha",
                    "kind": "image",
                    "labels": [],
                    "mime_type": "image/png",
                    "page_index": 0,
                    "page": 1,
                    "parser_signature": "parser-synthetic",
                    "source_digest": "synthetic-book-digest",
                    "page_context": "Synthetic figure about triangles.",
                    "size": 4,
                    "extras": {
                        "bound_caption": "Synthetic figure caption.",
                        "caption_source": "synthetic",
                        "bind_side": "below",
                        "bind_gap": None,
                        "bind_panel": False,
                        "bind_caption_block_id": "caption-block",
                        "front_matter": False,
                        "weak_candidate": False,
                    },
                }
            ],
            "passages": [
                {
                    "chunk_id": "synthetic-with-figure",
                    "text": "Triangles have three sides and a synthetic figure.",
                    "search_view": "triangles figure",
                    "page_index": 0,
                    "source_digest": "synthetic-book-digest",
                    "file_name": "synthetic-book.md",
                    "page": 1,
                    "page_label": "1",
                    "locator_kind": "page",
                    "block_ids": ["figure-block"],
                    "page_source": "synthetic",
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "",
                    "section": "With figure",
                    "ordinal": 0,
                    "metadata": {},
                },
                {
                    "chunk_id": "synthetic-without-figure",
                    "text": "Squares have four sides in a synthetic passage.",
                    "search_view": "squares four sides",
                    "page_index": 1,
                    "source_digest": "synthetic-book-digest",
                    "file_name": "synthetic-book.md",
                    "page": 2,
                    "page_label": "2",
                    "locator_kind": "page",
                    "block_ids": [],
                    "page_source": "synthetic",
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "",
                    "section": "Without figure",
                    "ordinal": 1,
                    "metadata": {},
                },
            ],
        }
    )

    with_figure = await pipeline.search("triangles figure", "synthetic-book", top_k=5)
    without_figure = await pipeline.search("squares four sides", "synthetic-book", top_k=5)

    assert with_figure["sources"][0]["chunk_id"] == "synthetic-with-figure"
    assert with_figure["sources"][0]["visual_asset_id"] == "asset-synthetic-figure"
    assert without_figure["sources"][0]["chunk_id"] == "synthetic-without-figure"
    assert "visual_asset_id" not in without_figure["sources"][0]
