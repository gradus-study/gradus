"""Read stable document ids through real upload, conversation, library and source endpoints."""

import json

from fastapi import FastAPI
import httpx
import pytest
import pytest_asyncio

from deeptutor.access.account import account_context
from deeptutor.adapters.tm_service.retrieval_endpoint import mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.api.routers import attachments, uploads
from deeptutor.services.rag.attachment_catalog import catalog
from tests.api.test_attachment_libraries import (
    send,
    target,
)
from tests.api.test_attachment_libraries import (
    students as students,  # noqa: F401
)

pytestmark = pytest.mark.asyncio
SECRET = "synthetic-source-by-id-secret"
TOKEN = "synthetic-source-by-id-token"


@pytest_asyncio.fixture
async def api():
    app = FastAPI()
    app.include_router(uploads.router, prefix="/files/uploads")
    app.include_router(attachments.router, prefix="/files/attachments")
    assert mount_tm_retrieval(app, {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": TOKEN})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        yield client


async def read(api, document_id, *, session_id, user_id="owner"):
    response = await api.post(
        "/internal/tm/source/text",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={
            "schema_version": "dt.source_text.v3",
            "user_id": user_id,
            "turn_id": "signed-turn",
            "grant": RetrievalGrantSigner(SECRET).issue(
                user_id, "", [], "signed-turn", 300, session_id=session_id
            ),
            "material": {"document_id": document_id},
            "range": {"kind": "all"},
            "include_page_images": True,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_sent_original_and_saved_original_keep_the_same_readable_id(
    api, students, open_chat, library_search
):
    with account_context("owner"):
        _, turn, row, _, url, _ = await send(api, open_chat)
        document_id = row["document_id"]
        before = await read(api, document_id, session_id=turn.session_id)
        assert before["material"] == {
            "source_type": "chat_attachment",
            "title": "notes.pdf",
            "document_id": document_id,
            "page_count": 1,
        }
        assert before["pages"][0]["text"] == "A synthetic lantern lights the synthetic harbor."
        target()
        saved = await api.post(
            url.rsplit("/", 1)[0] + "/save", json={"target_kb": "account:kb:my-materials"}
        )
        assert saved.status_code == 200, saved.text
        after = await read(api, document_id, session_id=turn.session_id)
        assert after["material"] == {**before["material"], "source_type": "my_materials"}
        assert after["pages"] == before["pages"]
        later = await read(api, document_id, session_id="another-signed-conversation")
        assert later == after


async def test_foreign_other_conversation_and_unsent_ids_equal_missing(
    api, students, open_chat, library_search
):
    with account_context("owner"):
        _, turn, row, _, _, _ = await send(api, open_chat)
        missing = await read(api, "missing", session_id=turn.session_id)
        assert missing == {
            "schema_version": "dt.source_text.v3",
            "outcome": "refused",
            "reason_code": "not_readable",
            "notes": [],
        }
        uploaded = await api.post(
            "/files/uploads", params={"filename": "unsent.txt"}, content=b"Synthetic unsent text"
        )
        assert uploaded.status_code == 201
        assert await read(api, uploaded.json()["upload_id"], session_id=turn.session_id) == missing
        assert await read(api, row["document_id"], session_id="other-conversation") == missing
    assert (
        await read(api, row["document_id"], session_id=turn.session_id, user_id="stranger")
        == missing
    )


@pytest.mark.parametrize("access_list", [[], ["stranger"], ["owner", "stranger"]])
async def test_source_read_rechecks_the_conversation_library_access_list(
    api, students, open_chat, library_search, access_list
):
    with account_context("owner"):
        _, turn, row, _, _, _ = await send(api, open_chat)
        allowed = await read(api, row["document_id"], session_id=turn.session_id)
        assert allowed["pages"][0]["text"] == "A synthetic lantern lights the synthetic harbor."
        with catalog() as db:
            db.execute(
                "UPDATE libraries SET access_list=? WHERE library_id=?",
                (json.dumps(access_list), row["library_id"]),
            )
        denied = await read(api, row["document_id"], session_id=turn.session_id)
        assert denied == await read(api, "missing", session_id=turn.session_id)
        assert denied["reason_code"] == "not_readable"
