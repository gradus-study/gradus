from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests._knowledge_router_import import import_knowledge_router
from tests._support.document_registry import register_documents
from tests.account_fixtures import auth_headers
from tests.api.knowledge_router.support import (
    _build_app,
    _get_with_asgi_client,
    _ready_kb_manager,
)

knowledge_router_module = import_knowledge_router()


@pytest.mark.asyncio
async def test_catalog_uses_last_searchable_page_when_page_count_times_out(
    monkeypatch, tmp_path
):
    manager = _ready_kb_manager(tmp_path)
    raw = manager.base_dir / "kb" / "raw"
    (raw / "synthetic.pdf").write_bytes(b"synthetic PDF bytes")
    document_id = register_documents(raw.parent / "metadata.json", ["synthetic.pdf"])[
        "synthetic.pdf"
    ]

    class TimedOutPageCount:
        async def build(self, *_args, **_kwargs):
            return SimpleNamespace(
                document=SimpleNamespace(
                    max_page=6, parse_state="parsed", source_digest="synthetic-digest"
                ),
                sections=(
                    {
                        "title": "Synthetic section",
                        "level": 1,
                        "start_page": 2,
                        "end_page": 6,
                        "locator_kind": "page",
                    },
                ),
                truncated=False,
            )

        async def page_count(self, *_args, **_kwargs):
            raise TimeoutError("synthetic page count timeout")

    from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds

    monkeypatch.setattr(
        BookCatalogBuilds,
        "of",
        classmethod(lambda _cls, _app: TimedOutPageCount()),
    )

    response = await _get_with_asgi_client(
        _build_app(),
        f"/api/knowledge-bases/kb/book-catalog?document_id={document_id}",
        headers=auth_headers(),
    )

    assert response.status_code == 200, response.text
    assert response.json()["page_count"] == 7
