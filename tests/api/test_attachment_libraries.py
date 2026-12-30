"""Conversation originals retain their identity across ownership-preserving library moves."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI
import httpx
import pytest

from deeptutor.access.account import account_context
from deeptutor.access.knowledge import account_kb_manager
from deeptutor.api.routers import attachments, file_preview, uploads
from deeptutor.knowledge.document_registry import document_registry
from deeptutor.services.rag import owned_document, resolve_attachment_original, unsent_uploads
from deeptutor.services.rag.attachment_catalog import catalog, require_conversation_library
from deeptutor.services.rag.library_search_client import from_env
from tests._support.chat import RecordingTutor
from tests._support.libraries import create_library
from tests._support.pdf_fixtures import PDFBuilder

pytestmark = pytest.mark.asyncio


@pytest.fixture
def api():
    app = FastAPI()
    app.include_router(uploads.router, prefix="/files/uploads")
    app.include_router(attachments.router, prefix="/files/attachments")
    app.include_router(file_preview.router, prefix="/api/file-preview")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test")


@pytest.fixture
def students(make_user):
    from tests._support.chat import DEFAULT_MODEL
    from tests.casdoor_fake import save_grant

    make_user("owner")
    make_user("stranger")
    save_grant(
        "owner",
        {
            "models": {
                "llm": [
                    {
                        "profile_id": DEFAULT_MODEL["profile_id"],
                        "model_ids": [DEFAULT_MODEL["model_id"]],
                    }
                ]
            }
        },
    )


async def send(api, open_chat, pages=None):
    from deeptutor.services.session import get_session_store

    builder = PDFBuilder()
    for text in pages or ["A synthetic lantern lights the synthetic harbor."]:
        builder.add_page().text((72, 72), text)
    data = builder.to_bytes()
    response = await api.post("/files/uploads", params={"filename": "notes.pdf"}, content=data)
    assert response.status_code == 201, response.text
    upload = response.json()
    chat = open_chat(account="owner", tutor=RecordingTutor(), store=get_session_store())
    turn = await chat.ask(
        "Read this", attachments=[{"type": "upload", "upload_id": upload["upload_id"]}]
    )
    row = owned_document(turn.session_id, upload["upload_id"])
    path = resolve_attachment_original(turn.session_id, upload["upload_id"], "notes.pdf")
    assert path.read_bytes() == data
    assert unsent_uploads.UnsentUploads.of_account().get(upload["upload_id"]) is None
    url = f"/files/attachments/{turn.session_id}/{upload['upload_id']}/notes.pdf"
    return chat, turn, row, path, url, data


async def test_long_sent_attachment_recall_and_conversation_scope(
    api, open_chat, students, library_search
):
    from deeptutor.services.rag import attachment_parse_status, search_attachment_chunks

    texts = [
        "The synthetic lantern illuminates the harbor entrance.",
        "A synthetic otter balances a violet pebble.",
        "Synthetic cloudberries grow beside the copper observatory.",
        *[f"Synthetic filler chapter {index} describes ordinary material." for index in range(18)],
    ]
    with account_context("owner"):
        _, turn, row, _, _, _ = await send(api, open_chat, texts)
        assert attachment_parse_status(turn.session_id, row["document_id"])["state"] == "parsed"
        assert [it["document_key"] for it in await inventory(row["library_id"])] == [
            row["document_id"]
        ]
        for question, expected in (
            ("Where does the lantern illuminate the harbor?", 0),
            ("What does the otter balance?", 1),
            ("Where do cloudberries grow?", 2),
        ):
            found = search_attachment_chunks(turn.session_id, question)
            assert expected in {it["page_index"] for it in found}
            assert all(it["document_key"] == row["document_id"] for it in found)
            assert all(it["vector_rank"] is None and it["score"] is not None for it in found)
        _, other_turn, other, _, _, _ = await send(api, open_chat, texts)
        with pytest.raises(ValueError, match="not this conversation attachment library"):
            search_attachment_chunks(turn.session_id, "otter", library_id=other["library_id"])
        assert all(
            it["document_key"] == other["document_id"]
            for it in search_attachment_chunks(other_turn.session_id, "otter")
        )
    with account_context("stranger"):
        with pytest.raises(ValueError, match="not this conversation attachment library"):
            search_attachment_chunks(turn.session_id, "otter", library_id=row["library_id"])
    assert not any(it["kind"] == "embeddings" for it in library_search.models.requests)


@pytest.mark.parametrize("offset,cleaned", [(-0.001, False), (0, True), (0.001, True)])
async def test_inactive_attachment_boundary_clears_service_and_text_then_reloads(
    api, open_chat, students, library_search, monkeypatch, offset, cleaned
):
    from deeptutor.services.rag import attachments as products
    from deeptutor.services.rag.attachment_store import get_attachment_store

    clock = SimpleNamespace(now=1_800_000_000.0)
    monkeypatch.setattr(products, "time", SimpleNamespace(time=lambda: clock.now))
    with account_context("owner"):
        chat, turn, row, original, _, data = await send(
            api,
            open_chat,
            [f"Synthetic lantern harbor navigation chapter {index}." for index in range(21)],
        )
        label, document_id = row["library_id"], row["document_id"]
        status = products.attachment_parse_status(turn.session_id, document_id)
        assert status["state"] == "parsed"
        folder = get_attachment_store().root / document_id
        before = {path.name: path.read_bytes() for path in folder.glob("parsed-*")}
        assert len(before) == 21
        last_active = clock.now
        clock.now += 30 * 86400 + offset
        assert await products.cleanup_inactive_attachment_products(
            activity_lookup=lambda _sid: last_active
        ) == int(cleaned)
        assert original.read_bytes() == data
        assert [it["document_key"] for it in await inventory(label)] == (
            [] if cleaned else [document_id]
        )
        assert {path.name: path.read_bytes() for path in folder.glob("parsed-*")} == (
            {} if cleaned else before
        )
        assert products.attachment_search_state(turn.session_id).passages == (0 if cleaned else 21)
        if cleaned:
            await chat.ask(
                "Find the lantern harbor in my previous file", session_id=turn.session_id
            )
            assert (
                products.attachment_parse_status(turn.session_id, document_id)["state"] == "parsed"
            )
            assert [it["document_key"] for it in await inventory(label)] == [document_id]
            assert 0 in {
                it["page_index"]
                for it in products.search_attachment_chunks(turn.session_id, "lantern harbor")
            }
            assert len(list(folder.glob("parsed-*"))) == 21


async def test_short_sent_attachment_does_not_create_a_service_library(
    api, open_chat, students, library_search
):
    from deeptutor.services.rag import attachment_parse_status, search_attachment_chunks

    with account_context("owner"):
        _, turn, row, _, _, _ = await send(
            api, open_chat, ["Synthetic short lantern harbor page."] * 20
        )
        assert attachment_parse_status(turn.session_id, row["document_id"])["page_count"] == 20
        assert search_attachment_chunks(turn.session_id, "lantern") == []
        status = await from_env().status({"schema_version": "lib.status.v2", "library_ids": []})
        assert row["library_id"] not in [item["library_id"] for item in status["libraries"]]


async def test_saved_long_document_is_not_expired_with_its_conversation(
    api, open_chat, students, library_search
):
    from deeptutor.services.rag import attachments as products

    with account_context("owner"):
        _, turn, row, _, url, data = await send(
            api, open_chat, [f"Synthetic lantern harbor page {index}." for index in range(21)]
        )
        _, label = target()
        response = await api.post(
            url.rsplit("/", 1)[0] + "/save", json={"target_kb": "account:kb:my-materials"}
        )
        assert response.status_code == 200, response.text
        assert (
            await products.cleanup_inactive_attachment_products(
                now=4e9, activity_lookup=lambda _sid: 0.0
            )
            == 0
        )
        assert (
            products.attachment_parse_status(turn.session_id, row["document_id"])["state"]
            == "parsed"
        )
        assert (await api.get(url)).content == data
        assert [it["document_key"] for it in await inventory(label)] == [row["document_id"]]
        assert await inventory(row["library_id"]) == []


async def test_failed_service_cleanup_is_retryable_without_losing_original_or_text(
    api, open_chat, students, library_search, monkeypatch
):
    from deeptutor.services.rag import attachments as products
    from deeptutor.services.rag.attachment_store import get_attachment_store

    with account_context("owner"):
        _, turn, row, original, _, data = await send(
            api, open_chat, [f"Synthetic lantern harbor page {index}." for index in range(21)]
        )
        label, document_id = row["library_id"], row["document_id"]
        folder = get_attachment_store().root / document_id
        before = {p.name: p.read_bytes() for p in folder.glob("parsed-*")}
        send_request = httpx.AsyncHTTPTransport.handle_async_request

        async def refuse_cleanup(transport, request):
            if request.url.path.endswith("/remove_document"):
                request.headers["Authorization"] = "Bearer synthetic-refused"
            return await send_request(transport, request)

        options = {"now": 4e9, "activity_lookup": lambda _sid: 0.0}
        with monkeypatch.context() as network:
            network.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse_cleanup)
            assert await products.cleanup_inactive_attachment_products(**options) == 0
        assert products.attachment_parse_status(turn.session_id, document_id)["state"] == "parsed"
        assert original.read_bytes() == data
        assert {p.name: p.read_bytes() for p in folder.glob("parsed-*")} == before
        assert [it["document_key"] for it in await inventory(label)] == [document_id]
        assert await products.cleanup_inactive_attachment_products(**options) == 1
        assert await inventory(label) == []
        assert list(folder.glob("parsed-*")) == []


async def test_republishing_after_cleanup_retries_a_failed_service_write(
    api, open_chat, students, library_search, monkeypatch
):
    from deeptutor.services.rag import attachments as products
    from deeptutor.services.rag.library_search_client import LibrarySearchServiceError

    with account_context("owner"):
        _, turn, row, original, _, _ = await send(
            api, open_chat, [f"Synthetic lantern harbor page {index}." for index in range(21)]
        )
        label, document_id = row["library_id"], row["document_id"]
        assert (
            await products.cleanup_inactive_attachment_products(
                now=4e9, activity_lookup=lambda _sid: 0.0
            )
            == 1
        )
        send_request = httpx.AsyncHTTPTransport.handle_async_request

        async def refuse_write(transport, request):
            if request.url.path.endswith("/add_document"):
                request.headers["Authorization"] = "Bearer synthetic-refused"
            return await send_request(transport, request)

        options = {
            "filename": row["filename"],
            "content": original,
            "media_type": "application/pdf",
        }
        with monkeypatch.context() as network:
            network.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse_write)
            with pytest.raises(LibrarySearchServiceError, match="add_document_http_401"):
                await products.submit_attachment_parse(turn.session_id, document_id, **options)
        assert await inventory(label) == []
        assert products.attachment_parse_status(turn.session_id, document_id)["state"] == "pending"
        assert (await products.submit_attachment_parse(turn.session_id, document_id, **options))[
            "state"
        ] == "parsed"
        assert [it["document_key"] for it in await inventory(label)] == [document_id]
        monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic-refused")
        with pytest.raises(LibrarySearchServiceError, match="search_http_401"):
            products.search_attachment_chunks(turn.session_id, "lantern")


async def index(row):
    document_id = row["document_id"]
    await from_env().add_document(
        {
            "schema_version": "lib.add_document.v1",
            "library_id": row["library_id"],
            "document_key": document_id,
            "vector_enabled": False,
            "passages": [
                {
                    "chunk_id": document_id + "-page",
                    "text": "Synthetic lantern harbor.",
                    "search_view": "Synthetic lantern harbor.",
                    "page_index": 0,
                    "source_digest": row["sha256"],
                    "file_name": row["filename"],
                    "ordinal": 0,
                    "page": 1,
                    "page_label": "1",
                    "locator_kind": "page",
                    "block_ids": [],
                    "page_source": None,
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "",
                    "section": None,
                    "metadata": {},
                }
            ],
        }
    )


async def inventory(label):
    response = await from_env().read(
        {
            "schema_version": "lib.read.v1",
            "kind": "documents",
            "library_id": label,
            "limit": 500,
        }
    )
    return response["documents"]


def target():
    manager = account_kb_manager()
    create_library(manager, "my-materials")
    folder = manager.get_knowledge_base_path("my-materials")
    return folder, json.loads((folder / "metadata.json").read_text())["library_search_label"]


async def test_saved_original_is_moved_and_survives_conversation_deletion(
    api,
    open_chat,
    students,
    library_search,
):
    with account_context("owner"):
        chat, turn, row, original, url, data = await send(api, open_chat)
        await index(row)
        folder, label = target()
        before = original.stat()
        response = await api.post(
            url.rsplit("/", 1)[0] + "/save", json={"target_kb": "account:kb:my-materials"}
        )
        assert response.status_code == 200, response.text
        moved = resolve_attachment_original(turn.session_id, row["document_id"], "notes.pdf")
        assert moved.is_relative_to(folder / "raw")
        assert moved.read_bytes() == data
        assert not original.exists()
        assert moved.stat().st_ino == before.st_ino
        assert list(document_registry(folder / "metadata.json")) == [row["document_id"]]
        assert [item["document_key"] for item in await inventory(label)] == [row["document_id"]]
        assert await inventory(row["library_id"]) == []
        assert await chat.store.delete_session(turn.session_id)
        assert (await api.get(url)).content == data
        assert moved.read_bytes() == data
        with catalog() as db:
            assert db.execute("SELECT * FROM libraries").fetchall() == []
        status = await from_env().status({"schema_version": "lib.status.v2", "library_ids": []})
        assert row["library_id"] not in [it["library_id"] for it in status["libraries"]]
        assert label in [it["library_id"] for it in status["libraries"]]
        assert [item["document_key"] for item in await inventory(label)] == [row["document_id"]]
        assert (
            await api.get(url.rsplit("/", 1)[0] + "/pages/1", params={"filename": "notes.pdf"})
        ).content[:2] == b"\xff\xd8"


async def test_a_generated_file_outlives_the_cleared_workspace(
    api, open_chat, students, library_search
):
    from deeptutor.core.stream import StreamEvent, StreamEventType
    from deeptutor.services.path_service import get_path_service
    from deeptutor.services.session import get_session_store

    with account_context("owner"):
        relative_path = Path("workspace/chat/chat/synthetic-turn/exec/generated.pptx")
        workspace_file = get_path_service().get_public_outputs_root() / relative_path
        workspace_file.parent.mkdir(parents=True)
        slide = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
            ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r>"
            "<a:t>Synthetic generated preview</a:t></a:r></a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:sld>"
        )
        with zipfile.ZipFile(workspace_file, "w") as archive:
            archive.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            archive.writestr("ppt/slides/slide1.xml", slide)

        async def tutor(_context, stream):
            await stream.emit(
                StreamEvent(
                    type=StreamEventType.SOURCES,
                    metadata={
                        "sources": [
                            {
                                "type": "artifact",
                                "filename": "generated.pptx",
                                "url": f"/files/outputs/{relative_path.as_posix()}",
                                "mime_type": (
                                    "application/vnd.openxmlformats-officedocument."
                                    "presentationml.presentation"
                                ),
                            }
                        ]
                    },
                )
            )
            await stream.content("Here is the generated file.", source="chat")

        chat = open_chat(account="owner", tutor=tutor, store=get_session_store())
        turn = await chat.ask("Make a synthetic file")
        assistant = (await chat.store.get_messages(turn.session_id))[-1]
        attachment = assistant["attachments"][0]
        attachment_id = attachment["id"]
        url = attachment["url"]
        assert "Synthetic generated preview" in attachment["extracted_text"]
        copied = resolve_attachment_original(turn.session_id, attachment_id, "generated.pptx")
        assert copied is not None
        assert copied.read_bytes() == workspace_file.read_bytes()
        shutil.rmtree(workspace_file.parents[4])
        assert not workspace_file.exists()
        assert (await api.get(url)).content == copied.read_bytes()
        assert copied.is_file()
        assert await chat.store.delete_session(turn.session_id)
        assert not copied.exists()


async def test_foreign_original_preview_and_save_are_indistinguishable_from_missing(
    api,
    open_chat,
    students,
    library_search,
):
    with account_context("owner"):
        _, _, row, _, url, data = await send(api, open_chat)
        assert (await api.get(url)).content == data
    with account_context("stranger"):
        missing = url.replace(row["document_id"], "0" * 32)
        for suffix, method, kwargs in (
            ("", "get", {}),
            ("/pages/1", "get", {"params": {"filename": "notes.pdf"}}),
            ("/save", "post", {}),
        ):
            first = url if not suffix else url.rsplit("/", 1)[0] + suffix
            second = missing if not suffix else missing.rsplit("/", 1)[0] + suffix
            actual = await getattr(api, method)(first, **kwargs)
            absent = await getattr(api, method)(second, **kwargs)
            assert actual.status_code == absent.status_code == 404
            assert actual.json() == absent.json()
        response = await api.get("/api/file-preview/pdf", params={"source": url})
        absent = await api.get("/api/file-preview/pdf", params={"source": missing})
        assert response.status_code == absent.status_code == 404
        assert response.json() == absent.json()


@pytest.mark.parametrize("access_list", [[], ["stranger"], ["owner", "stranger"]])
async def test_attachment_library_access_list_denies_original_preview_and_save(
    api, open_chat, students, library_search, access_list
):
    with account_context("owner"):
        _, _, row, original, url, data = await send(api, open_chat)
        assert (await api.get(url)).content == data
        with catalog() as db:
            db.execute(
                "UPDATE libraries SET access_list=? WHERE library_id=?",
                (json.dumps(access_list), row["library_id"]),
            )
        assert original.read_bytes() == data
        missing = url.replace(row["document_id"], "0" * 32)
        for suffix, method, kwargs in (
            ("", "get", {}),
            ("/pages/1", "get", {"params": {"filename": "notes.pdf"}}),
            ("/save", "post", {}),
        ):
            actual_url = url if not suffix else url.rsplit("/", 1)[0] + suffix
            missing_url = missing if not suffix else missing.rsplit("/", 1)[0] + suffix
            actual = await getattr(api, method)(actual_url, **kwargs)
            absent = await getattr(api, method)(missing_url, **kwargs)
            assert actual.status_code == absent.status_code == 404
            assert actual.json() == absent.json()
        actual = await api.get("/api/file-preview/pdf", params={"source": url})
        absent = await api.get("/api/file-preview/pdf", params={"source": missing})
        assert actual.status_code == absent.status_code == 404
        assert actual.json() == absent.json()
        with catalog() as db:
            db.execute(
                "UPDATE libraries SET access_list=? WHERE library_id=?",
                (json.dumps(["owner"]), row["library_id"]),
            )
        assert (await api.get(url)).content == data


@pytest.mark.parametrize("offset,deleted", [(-0.001, False), (0, True), (0.001, True)])
async def test_unsent_expiry_boundary_uses_the_upload_clock(
    api, students, monkeypatch, offset, deleted
):
    clock = SimpleNamespace(now=1_700_000_000.0)
    monkeypatch.setattr(unsent_uploads, "time", SimpleNamespace(time=lambda: clock.now))
    with account_context("owner"):
        response = await api.post(
            "/files/uploads", params={"filename": "draft.txt"}, content=b"draft"
        )
        upload = response.json()
        clock.now = upload["expires_at"] + offset
        assert unsent_uploads.UnsentUploads.of_account().sweep() == int(deleted)
        assert (await api.get(f"/files/uploads/{upload['upload_id']}/content")).status_code == (
            404 if deleted else 200
        )


async def test_sending_releases_the_account_upload_quota(
    api,
    open_chat,
    students,
    library_search,
    monkeypatch,
):
    monkeypatch.setattr(unsent_uploads, "MAX_UNSENT_FILES", 1)
    with account_context("owner"):
        await send(api, open_chat)
        response = await api.post(
            "/files/uploads", params={"filename": "next.txt"}, content=b"next"
        )
        assert response.status_code == 201, response.text
        assert (
            await api.get(f"/files/uploads/{response.json()['upload_id']}/content")
        ).content == b"next"


async def test_service_move_rejection_leaves_source_complete_and_target_empty(
    api,
    open_chat,
    students,
    library_search,
    monkeypatch,
):
    with account_context("owner"):
        _, turn, row, original, url, data = await send(api, open_chat)
        await index(row)
        folder, label = target()
        actual = row["library_id"]
        send_request = httpx.AsyncHTTPTransport.handle_async_request

        async def refuse_move(transport, request):
            if request.url.path.endswith("/move_document"):
                request.headers["Authorization"] = "Bearer refused-by-real-service"
            return await send_request(transport, request)

        with monkeypatch.context() as network:
            network.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse_move)
            response = await api.post(
                url.rsplit("/", 1)[0] + "/save", json={"target_kb": "account:kb:my-materials"}
            )
            assert response.status_code == 503, response.text
        assert original.read_bytes() == data
        assert (
            resolve_attachment_original(turn.session_id, row["document_id"], "notes.pdf")
            == original
        )
        assert list((folder / "raw").rglob("*.pdf")) == []
        assert document_registry(folder / "metadata.json") == {}
        assert [it["document_key"] for it in await inventory(actual)] == [row["document_id"]]
        status = await from_env().status({"schema_version": "lib.status.v2", "library_ids": []})
        assert label not in [it["library_id"] for it in status["libraries"]]


async def test_deleting_conversation_removes_backend_and_service_library(
    api,
    open_chat,
    students,
    library_search,
):
    with account_context("owner"):
        chat, turn, row, original, url, _ = await send(api, open_chat)
        await index(row)
        assert await chat.store.delete_session(turn.session_id)
        assert not original.exists()
        assert (await api.get(url)).status_code == 404
        with catalog() as db:
            assert db.execute("SELECT * FROM libraries").fetchall() == []
            assert db.execute("SELECT * FROM documents").fetchall() == []
        status = await from_env().status({"schema_version": "lib.status.v2", "library_ids": []})
        assert row["library_id"] not in [it["library_id"] for it in status["libraries"]]


async def test_delete_guard_rejects_my_materials_library_and_leaves_it_in_service(
    students,
    library_search,
):
    from deeptutor.access.account import account_context

    with account_context("owner"):
        _, label = target()
        await from_env().add_document(
            {
                "schema_version": "lib.add_document.v1",
                "library_id": label,
                "document_key": "saved-synthetic",
                "vector_enabled": False,
                "passages": [
                    {
                        "chunk_id": "saved-synthetic-page",
                        "text": "Saved synthetic material.",
                        "search_view": "Saved synthetic material.",
                        "page_index": 0,
                        "source_digest": "synthetic",
                        "file_name": "saved.txt",
                        "ordinal": 0,
                        "page": 1,
                        "page_label": "1",
                        "locator_kind": "page",
                        "block_ids": [],
                        "page_source": None,
                        "alignment_score": None,
                        "alignment_method": None,
                        "reference_text": "",
                        "section": None,
                        "metadata": {},
                    }
                ],
            }
        )
        with catalog() as db:
            with pytest.raises(ValueError, match="not a conversation attachment library"):
                require_conversation_library(db, label)
        assert [item["document_key"] for item in await inventory(label)] == ["saved-synthetic"]
        status = await from_env().status({"schema_version": "lib.status.v2", "library_ids": []})
        assert label in [it["library_id"] for it in status["libraries"]]


async def test_failed_backend_rename_compensates_the_service_move(
    api,
    open_chat,
    students,
    library_search,
):
    with account_context("owner"):
        _, turn, row, original, url, data = await send(api, open_chat)
        await index(row)
        folder, label = target()
        # A real filesystem conflict rejects the rename after the service accepted the move.
        (folder / "raw" / "conversation").write_bytes(b"synthetic path conflict")
        response = await api.post(
            url.rsplit("/", 1)[0] + "/save", json={"target_kb": "account:kb:my-materials"}
        )
        assert response.status_code == 500, response.text
        assert original.read_bytes() == data
        assert (await api.get(url)).content == data
        assert [it["document_key"] for it in await inventory(row["library_id"])] == [
            row["document_id"]
        ]
        assert await inventory(label) == []
        assert document_registry(folder / "metadata.json") == {}
        assert (
            owned_document(turn.session_id, row["document_id"])["library_id"] == row["library_id"]
        )
        with catalog() as db:
            assert db.execute("SELECT * FROM move_intents").fetchall() == []


async def test_reopening_catalog_recovers_an_interrupted_remote_and_raw_move(
    api,
    open_chat,
    students,
    library_search,
):
    import asyncio

    from deeptutor.knowledge.document_registry import register_library_document
    from deeptutor.services.rag.attachment_catalog import begin_move

    with account_context("owner"):
        _, turn, row, original, url, data = await send(api, open_chat)
        await index(row)
        folder, label = target()
        metadata_path = folder / "metadata.json"
        before = json.loads(metadata_path.read_text())
        destination = folder / "raw" / "recovered.pdf"
        with catalog() as db:
            begin_move(
                db,
                row["document_id"],
                row["library_id"],
                label,
                original,
                destination,
                metadata_path,
                before,
                True,
            )
        await from_env().move_document(
            {
                "schema_version": "lib.move_document.v1",
                "document_key": row["document_id"],
                "source_library_id": row["library_id"],
                "target_library_id": label,
            }
        )
        original.rename(destination)
        register_library_document(metadata_path, "recovered.pdf", document_id=row["document_id"])
        # The next catalog access replays the interrupted move before answering.
        await asyncio.to_thread(owned_document, turn.session_id, row["document_id"])
        assert original.read_bytes() == data
        assert not destination.exists()
        assert (await api.get(url)).content == data
        assert json.loads(metadata_path.read_text()) == before
        assert [it["document_key"] for it in await inventory(row["library_id"])] == [
            row["document_id"]
        ]
        assert await inventory(label) == []
        assert owned_document(turn.session_id, row["document_id"])["saved_reference"] is None
