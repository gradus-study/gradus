# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._knowledge_router_import import import_knowledge_router
from tests._support.library_seed import seed_library
from tests.account_fixtures import auth_headers

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover - optional dependency in lightweight envs
    FastAPI = None
    TestClient = None

pytestmark = pytest.mark.skipif(
    FastAPI is None or TestClient is None, reason="fastapi not installed"
)

if FastAPI is not None and TestClient is not None:
    knowledge_router_module = import_knowledge_router()
    router = knowledge_router_module.router
else:  # pragma: no cover - optional dependency in lightweight envs
    knowledge_router_module = None
    router = None


from tests.api.knowledge_router.support import (
    _RAW_FILE_BYTES,
    _build_app,
    _get_with_asgi_client,
    _ready_kb_manager,
    _store_entry,
    _upload_payload,
)


def test_list_files_accepts_default_alias(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "actual-kb",
        {
            "path": "actual-kb",
            "status": "ready",
        },
    )
    raw_dir = manager.base_dir / "actual-kb" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "demo.txt").write_text("hello", encoding="utf-8")
    _register_doc(raw_dir.parent, "demo.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/default/files")

    assert response.status_code == 200
    assert response.json()["files"][0]["name"] == "demo.txt"


def test_list_reports_persisted_indexing_error() -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "broken-kb",
        {
            "path": "broken-kb",
            "status": "error",
            "progress": {"stage": "error", "error": "Synthetic indexing failure"},
        },
    )
    (manager.base_dir / "broken-kb").mkdir(parents=True, exist_ok=True)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases")

    assert response.status_code == 200
    [item] = response.json()
    assert item["status"] == "error"
    assert item["progress"]["stage"] == "error"
    assert item["progress"]["error"] == "Synthetic indexing failure"


def test_list_keeps_a_library_whose_record_cannot_be_read() -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "good-kb", {"path": "good-kb", "status": "ready"})
    # Progress is an object; text in its place is what a damaged catalog looks like.
    _store_entry(
        manager, "broken-kb", {"path": "broken-kb", "status": "ready", "progress": "damaged"}
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases")

    assert response.status_code == 200
    rows = {item["name"]: item for item in response.json()}
    assert set(rows) == {"good-kb", "broken-kb"}
    assert rows["good-kb"]["status"] == "ready"
    assert rows["broken-kb"]["status"] == "error"
    assert rows["broken-kb"]["progress"]["stage"] == "error"
    assert "broken-kb" in rows["broken-kb"]["progress"]["error"]


def test_list_returns_registered_libraries_and_the_selected_default() -> None:
    manager = knowledge_router_module.current_kb_manager()
    from tests._support.libraries import create_library

    for name in ("kb-a", "kb-b", "kb-c"):
        create_library(manager, name)
    manager.set_default("kb-b")
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases")

    assert response.status_code == 200
    rows = response.json()
    assert [item["name"] for item in rows] == ["kb-a", "kb-b", "kb-c"]
    assert [item["name"] for item in rows if item["is_default"]] == ["kb-b"]


def test_create_folder_makes_subdir(monkeypatch, tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/kb/folders", json={"path": "Papers/2024"})

    assert response.status_code == 200
    assert response.json()["path"] == "Papers/2024"
    assert (manager.base_dir / "kb" / "raw" / "Papers" / "2024").is_dir()


def test_create_folder_rejects_traversal(monkeypatch, tmp_path: Path) -> None:
    _ready_kb_manager(tmp_path)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/kb/folders", json={"path": "../escape"})

    assert response.status_code == 400


def test_list_files_returns_nested_tree(monkeypatch, tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    raw = manager.base_dir / "kb" / "raw"
    (raw / "Papers").mkdir(parents=True)
    (raw / "Papers" / "a.pdf").write_text("%PDF-1.4\n", encoding="utf-8")
    (raw / "root.txt").write_text("hi", encoding="utf-8")
    (raw / "Empty").mkdir()
    for name in ("Papers/a.pdf", "root.txt"):
        _register_doc(raw.parent, name)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/kb/files")

    assert response.status_code == 200
    entries = {e["name"]: e for e in response.json()["files"]}
    assert entries["Papers"]["type"] == "folder"
    assert entries["Empty"]["type"] == "folder"  # empty folder still shows
    assert entries["Papers/a.pdf"]["type"] == "file"
    assert entries["root.txt"]["type"] == "file"


def test_remote_kb_file_listing_is_empty_without_creating_local_storage(
    monkeypatch, tmp_path: Path
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    manager.register_lightrag_server_kb("remote", "http://localhost:9621")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/remote/files")

    assert response.status_code == 200
    assert response.json() == {"files": []}
    assert not (manager.base_dir / "remote").exists()


@pytest.mark.parametrize(
    ("method", "url", "kwargs"),
    [
        ("get", "/api/knowledge-bases/remote/documents/doc-1/file", {}),
        ("get", "/api/knowledge-bases/remote/documents/doc-1/preview-text", {}),
        ("delete", "/api/knowledge-bases/remote/documents/doc-1", {}),
        ("post", "/api/knowledge-bases/remote/folders", {"json": {"path": "notes"}}),
        (
            "post",
            "/api/knowledge-bases/remote/files/move",
            {"json": {"document_id": "doc-1", "dest_folder": "notes"}},
        ),
        ("post", "/api/knowledge-bases/remote/upload", {"files": _upload_payload()}),
    ],
)
def test_remote_kb_rejects_local_file_operations_without_creating_storage(
    monkeypatch, tmp_path: Path, method: str, url: str, kwargs: dict
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    manager.register_lightrag_server_kb("remote", "http://localhost:9621")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = getattr(client, method)(url, **kwargs)

    assert response.status_code == 409
    assert "external resource" in response.json()["detail"]
    assert not (manager.base_dir / "remote").exists()


def test_list_files_returns_404_for_unknown_kb_without_creating_storage(
    monkeypatch, tmp_path: Path
) -> None:
    manager = knowledge_router_module.current_kb_manager()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/missing/files")

    assert response.status_code == 404
    assert not (manager.base_dir / "missing").exists()


def _register_doc(kb_dir: Path, rel_path: str) -> str:
    from tests._support.document_registry import register_documents

    return register_documents(kb_dir / "metadata.json", [rel_path])[rel_path]


def test_raw_file_download_rejects_unregistered_and_traversal(monkeypatch, tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    (manager.base_dir / "secret.txt").write_text("secret", encoding="utf-8")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/kb/documents/%2E%2E%2Fsecret.txt/file")
        missing = client.get("/api/knowledge-bases/kb/documents/unknown-id/file")

    assert response.status_code == 404
    assert missing.status_code == 404


def test_legacy_path_routes_are_removed(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    (manager.base_dir / "kb" / "raw" / "demo.txt").write_text("hello", encoding="utf-8")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        assert client.get("/api/knowledge-bases/kb/files/demo.txt").status_code == 404
        assert client.get("/api/knowledge-bases/kb/file-preview-text/demo.txt").status_code == 404
        assert client.delete("/api/knowledge-bases/kb/files/demo.txt").status_code == 404


@pytest.mark.parametrize(
    ("range_header", "status", "content_range", "body_slice"),
    [
        ("bytes=0-1023", 206, "bytes 0-1023/4096", slice(0, 1024)),
        ("bytes=-512", 206, "bytes 3584-4095/4096", slice(3584, 4096)),
        ("bytes=100-", 206, "bytes 100-4095/4096", slice(100, 4096)),
        (None, 200, None, slice(None)),
    ],
)
@pytest.mark.asyncio
async def test_raw_file_route_honours_http_range(
    monkeypatch,
    tmp_path: Path,
    range_header: str | None,
    status: int,
    content_range: str | None,
    body_slice: slice,
) -> None:
    manager = _ready_kb_manager(tmp_path)
    kb_dir = manager.base_dir / "kb"
    (kb_dir / "raw" / "book.pdf").write_bytes(_RAW_FILE_BYTES)
    doc_id = _register_doc(kb_dir, "book.pdf")
    headers = {} if range_header is None else {"Range": range_header}

    response = await _get_with_asgi_client(
        _build_app(), f"/api/knowledge-bases/kb/documents/{doc_id}/file", headers
    )

    expected = _RAW_FILE_BYTES[body_slice]
    assert response.status_code == status
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == 'inline; filename="book.pdf"'
    assert int(response.headers["content-length"]) == len(expected)
    assert response.content == expected
    if content_range is None:
        assert "content-range" not in response.headers
    else:
        assert response.headers["content-range"] == content_range


@pytest.mark.asyncio
async def test_raw_file_route_rejects_unsatisfiable_range(monkeypatch, tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    kb_dir = manager.base_dir / "kb"
    (kb_dir / "raw" / "book.pdf").write_bytes(_RAW_FILE_BYTES)
    doc_id = _register_doc(kb_dir, "book.pdf")

    response = await _get_with_asgi_client(
        _build_app(),
        f"/api/knowledge-bases/kb/documents/{doc_id}/file",
        {"Range": "bytes=4096-"},
    )

    assert response.status_code == 416
    assert response.headers["content-range"] == "bytes */4096"
    assert response.content == b""


@pytest.mark.asyncio
async def test_raw_file_range_request_rejects_invalid_registry_path(
    monkeypatch, tmp_path: Path
) -> None:
    manager = _ready_kb_manager(tmp_path)
    kb_dir = manager.base_dir / "kb"
    (manager.base_dir / "secret.txt").write_text("secret", encoding="utf-8")
    (kb_dir / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_documents": {
                    "../secret.txt": {"document_id": "bad-doc", "path": "../secret.txt"}
                }
            }
        ),
        encoding="utf-8",
    )

    response = await _get_with_asgi_client(
        _build_app(),
        "/api/knowledge-bases/kb/documents/bad-doc/file",
        {"Range": "bytes=0-1"},
    )

    assert response.status_code == 403
    assert "content-range" not in response.headers


@pytest.mark.asyncio
async def test_raw_file_range_request_missing_file_is_404(monkeypatch, tmp_path: Path) -> None:
    _ready_kb_manager(tmp_path)

    response = await _get_with_asgi_client(
        _build_app(),
        "/api/knowledge-bases/kb/documents/missing-doc/file",
        {"Range": "bytes=0-1"},
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_remote_kb_rejects_ranged_file_read_without_creating_storage(
    monkeypatch, tmp_path: Path
) -> None:
    manager = knowledge_router_module.current_kb_manager()
    manager.register_lightrag_server_kb("remote", "http://localhost:9621")

    response = await _get_with_asgi_client(
        _build_app(),
        "/api/knowledge-bases/remote/documents/demo-id/file",
        {"Range": "bytes=0-1023"},
    )

    assert response.status_code == 409
    assert not (manager.base_dir / "remote").exists()


def test_upload_preserves_folder_structure(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/upload",
            files=[("files", ("note.txt", b"hi", "text/plain"))],
            data={"rel_paths": "MyFolder/sub/note.txt"},
        )

    assert response.status_code == 200
    assert (manager.base_dir / "kb" / "raw" / "MyFolder" / "sub" / "note.txt").is_file()


def test_upload_allows_same_filename_in_different_folders(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/upload",
            files=[
                ("files", ("note.txt", b"one", "text/plain")),
                ("files", ("note.txt", b"two", "text/plain")),
            ],
            data={"rel_paths": ["ModuleA/note.txt", "ModuleB/note.txt"]},
        )

    assert response.status_code == 200
    assert (manager.base_dir / "kb" / "raw" / "ModuleA" / "note.txt").is_file()
    assert (manager.base_dir / "kb" / "raw" / "ModuleB" / "note.txt").is_file()


def test_upload_places_a_batch_under_dest_subdir(tmp_path: Path) -> None:
    """A folder pick reports paths relative to the chosen directory, so its
    ancestors never reach the server. dest_subdir re-attaches the batch where
    it belongs instead of stacking every batch at the KB root (#866)."""
    manager = _ready_kb_manager(tmp_path)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/upload",
            files=[("files", ("README.txt", b"cli", "text/plain"))],
            data={
                "rel_paths": "DingTalkCLI/README.txt",
                "dest_subdir": "AppDev",
            },
        )

    assert response.status_code == 200
    raw = manager.base_dir / "kb" / "raw"
    assert (raw / "AppDev" / "DingTalkCLI" / "README.txt").is_file()
    assert not (raw / "DingTalkCLI").exists()


def test_upload_dest_subdir_refuses_traversal(tmp_path: Path) -> None:
    """dest_subdir is caller-supplied, so it goes through the same guard as a
    directory upload's own relative path — it can never escape raw/."""
    manager = _ready_kb_manager(tmp_path)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/upload",
            files=[("files", ("note.txt", b"hi", "text/plain"))],
            data={"dest_subdir": "../../escaped"},
        )

    assert response.status_code == 400
    assert not (manager.base_dir.parent / "escaped").exists()


def test_upload_without_dest_subdir_is_unchanged(tmp_path: Path) -> None:
    """The parameter is optional; omitting it keeps the previous placement."""
    manager = _ready_kb_manager(tmp_path)

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/upload",
            files=[("files", ("note.txt", b"hi", "text/plain"))],
            data={"rel_paths": "Folder/note.txt"},
        )

    assert response.status_code == 200
    assert (manager.base_dir / "kb" / "raw" / "Folder" / "note.txt").is_file()


def test_move_file_into_folder(monkeypatch, tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    kb_dir = manager.base_dir / "kb"
    raw = kb_dir / "raw"
    (raw / "demo.txt").write_text("hi", encoding="utf-8")
    (raw / "Papers").mkdir()
    doc_id = _register_doc(kb_dir, "demo.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"document_id": doc_id, "dest_folder": "Papers"},
        )

    assert response.status_code == 200
    assert response.json()["document_id"] == doc_id
    assert response.json()["path"] == "Papers/demo.txt"
    assert (raw / "Papers" / "demo.txt").is_file()
    assert not (raw / "demo.txt").exists()


def test_rename_and_move_keeps_document_id_accessible(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    kb_dir = manager.base_dir / "kb"
    raw = kb_dir / "raw"
    (raw / "original.txt").write_text("persistent document body", encoding="utf-8")
    _register_doc(kb_dir, "original.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        listed = client.get("/api/knowledge-bases/kb/files")
        assert listed.status_code == 200
        doc_id = listed.json()["files"][0]["document_id"]
        assert doc_id

        moved = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={
                "document_id": doc_id,
                "dest_folder": "Archive/2026",
                "filename": "renamed.txt",
            },
        )
        assert moved.status_code == 200
        assert moved.json()["document_id"] == doc_id
        assert moved.json()["path"] == "Archive/2026/renamed.txt"

        # Original document_id still opens both the raw file and preview text.
        raw_res = client.get(f"/api/knowledge-bases/kb/documents/{doc_id}/file")
        assert raw_res.status_code == 200
        assert raw_res.text == "persistent document body"
        assert 'filename="renamed.txt"' in raw_res.headers["content-disposition"]

        preview_res = client.get(f"/api/knowledge-bases/kb/documents/{doc_id}/preview-text")
        assert preview_res.status_code == 200
        assert preview_res.text == "persistent document body"

        listed_after = client.get("/api/knowledge-bases/kb/files")
        files_after = [e for e in listed_after.json()["files"] if e["type"] == "file"]
        assert len(files_after) == 1
        assert files_after[0]["document_id"] == doc_id
        assert files_after[0]["name"] == "Archive/2026/renamed.txt"


def test_move_rejects_invalid_rename_filename(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    kb_dir = manager.base_dir / "kb"
    raw = kb_dir / "raw"
    (raw / "source.txt").write_text("keep", encoding="utf-8")
    doc_id = _register_doc(kb_dir, "source.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        for bad_name in ("../escape.txt", "sub/name.txt", "", ".."):
            response = client.post(
                "/api/knowledge-bases/kb/files/move",
                json={"document_id": doc_id, "dest_folder": "", "filename": bad_name},
            )
            assert response.status_code == 400


def test_move_noop_same_destination_preserves_document_id(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    kb_dir = manager.base_dir / "kb"
    raw = kb_dir / "raw"
    (raw / "same.txt").write_text("unchanged", encoding="utf-8")
    doc_id = _register_doc(kb_dir, "same.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"document_id": doc_id, "dest_folder": ""},
        )

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "document_id": doc_id, "path": "same.txt"}


def test_move_refuses_to_replace_same_named_target_file(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    kb_dir = manager.base_dir / "kb"
    raw = kb_dir / "raw"
    (raw / "source.txt").write_text("source contents", encoding="utf-8")
    (raw / "Target").mkdir()
    target = raw / "Target" / "source.txt"
    target.write_text("keep these contents", encoding="utf-8")
    doc_id = _register_doc(kb_dir, "source.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"document_id": doc_id, "dest_folder": "Target"},
        )

    assert response.status_code == 409
    assert target.read_text(encoding="utf-8") == "keep these contents"
    assert (raw / "source.txt").read_text(encoding="utf-8") == "source contents"


@pytest.mark.parametrize("artifact", ["bib", "corrupt"])
def test_move_indexed_source_refused_without_mutation(monkeypatch, tmp_path, artifact):
    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    raw = kb / "raw"
    (raw / "Folder").mkdir()
    (raw / "Folder" / "book.txt").write_text("synthetic", encoding="utf-8")
    doc_id = _register_doc(kb, "Folder/book.txt")
    if artifact in {"bib", "corrupt"}:
        (kb / "doc_meta.json").write_text(
            json.dumps({"Folder/book.txt": {"bib": {"title": "Synthetic"}}})
            if artifact == "bib"
            else "{",
            encoding="utf-8",
        )
    before = {str(p.relative_to(kb)): p.read_bytes() for p in kb.rglob("*") if p.is_file()}
    with TestClient(_build_app()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"document_id": doc_id, "dest_folder": "New"},
        )
    assert response.status_code == 409
    assert "move" in response.json()["detail"].lower()
    assert not (raw / "New").exists()
    assert before == {str(p.relative_to(kb)): p.read_bytes() for p in kb.rglob("*") if p.is_file()}


def test_move_rolls_back_file_when_registry_update_fails(monkeypatch, tmp_path: Path) -> None:
    import deeptutor.knowledge.document_registry as registry_mod

    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    raw = kb / "raw"
    (raw / "Folder").mkdir(parents=True)
    (raw / "Folder" / "book.txt").write_text("rollback contents", encoding="utf-8")
    doc_id = _register_doc(kb, "Folder/book.txt")

    def boom(*_args, **_kwargs) -> None:
        raise RuntimeError("injected registry write failure")

    monkeypatch.setattr(registry_mod, "move_library_document", boom)

    with TestClient(_build_app(), raise_server_exceptions=False) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"document_id": doc_id, "dest_folder": "New", "filename": "renamed.txt"},
        )
        assert response.status_code == 500
        assert (raw / "Folder" / "book.txt").read_text(encoding="utf-8") == "rollback contents"
        assert not (raw / "New" / "renamed.txt").exists()

        opened = client.get(f"/api/knowledge-bases/kb/documents/{doc_id}/file")
        assert opened.status_code == 200
        assert opened.text == "rollback contents"


def test_catalog_lookup_reads_document_id_without_writing_and_opens_file(tmp_path: Path) -> None:
    from deeptutor.services.kb_catalog.books import BookCatalog, CatalogRequest

    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    raw = kb / "raw"
    (raw / "direct.txt").write_text("opened via catalog", encoding="utf-8")
    registered_id = _register_doc(kb, "direct.txt")
    before = (kb / "metadata.json").read_bytes()

    catalog = BookCatalog(user_id="test-admin", is_admin=True, request=CatalogRequest())
    from deeptutor.services.kb_catalog.books import LibraryRow

    row = LibraryRow(
        kb_id="admin:kb:kb",
        name="kb",
        source="admin",
        base_dir=manager.base_dir,
        queue_key="admin:kb:kb",
        read_only=False,
        available=True,
    )
    items = catalog._items(row, [])
    assert len(items) == 1
    doc_id = items[0].document_id
    assert isinstance(doc_id, str) and doc_id
    assert doc_id == registered_id
    assert (kb / "metadata.json").read_bytes() == before

    # Same document_id persists on subsequent catalog reads.
    assert catalog._items(row, [])[0].document_id == doc_id

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get(f"/api/knowledge-bases/kb/documents/{doc_id}/file")
    assert response.status_code == 200
    assert response.text == "opened via catalog"


def test_catalog_skips_a_raw_file_that_disappears_during_scan(monkeypatch, tmp_path: Path) -> None:
    from deeptutor.services.kb_catalog.books import BookCatalog, CatalogRequest, LibraryRow

    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    target = kb / "raw" / "vanished.txt"
    target.write_text("synthetic", encoding="utf-8")
    _register_doc(kb, "vanished.txt")
    real_stat = Path.stat

    def stat(path: Path, *args, **kwargs):
        if path == target:
            raise OSError("synthetic file vanished")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    catalog = BookCatalog(user_id="test-admin", is_admin=True, request=CatalogRequest())
    row = LibraryRow(
        kb_id="admin:kb:kb",
        name="kb",
        source="admin",
        base_dir=manager.base_dir,
        queue_key="admin:kb:kb",
        read_only=False,
        available=True,
    )

    assert catalog._raw_items(
        row,
        kb,
        {},
        {},
        [],
        documents=[target],
    ) == ([], set())


def test_unregistered_raw_file_listing_requires_migration_and_does_not_write(tmp_path, caplog):
    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    (kb / "raw" / "legacy.txt").write_text("synthetic legacy file", encoding="utf-8")
    metadata = kb / "metadata.json"
    metadata.write_text('{"library_search_label":"legacy"}', encoding="utf-8")
    before = metadata.read_bytes()
    with TestClient(_build_app(), headers=auth_headers()) as client:
        listed = client.get("/api/knowledge-bases/kb/files")
    assert listed.status_code == 403, listed.text
    assert "document id migration" in listed.json()["detail"]
    assert "scripts/migrate/backfill_library_registry.py" in listed.json()["detail"]
    assert "document id migration" in caplog.text
    assert metadata.read_bytes() == before
    assert (kb / "raw" / "legacy.txt").read_text() == "synthetic legacy file"


@pytest.mark.parametrize("operations", [("move", "delete"), ("move", "move"), ("delete", "delete")])
def test_concurrent_document_operations_keep_files_and_registry_consistent(
    tmp_path, library_search, operations
):
    from concurrent.futures import ThreadPoolExecutor
    import contextvars
    import threading

    from deeptutor.knowledge.document_registry import document_registry

    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    (kb / "raw" / "doc.txt").write_text("synthetic concurrent operations", encoding="utf-8")
    document_id = _register_doc(kb, "doc.txt")
    start = threading.Barrier(2)
    headers = auth_headers()

    def operate(operation, index):
        with TestClient(_build_app(), headers=headers) as client:
            start.wait(timeout=10)
            if operation == "delete":
                return client.delete(f"/api/knowledge-bases/kb/documents/{document_id}")
            return client.post(
                "/api/knowledge-bases/kb/files/move",
                json={"document_id": document_id, "dest_folder": f"folder-{index}"},
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, operate, operation, index)
            for index, operation in enumerate(operations)
        ]
        responses = [future.result(timeout=30) for future in futures]
    registry = document_registry(kb / "metadata.json")
    raw_files = [path.relative_to(kb / "raw").as_posix() for path in (kb / "raw").rglob("*.txt")]
    if "delete" in operations:
        assert sorted(response.status_code for response in responses) in ([200, 200], [200, 404])
        assert registry == {}
        assert raw_files == []
    else:
        assert [response.status_code for response in responses] == [200, 200]
        assert set(registry) == {document_id}
        assert raw_files == [registry[document_id]["path"]]
        assert raw_files[0] in {"folder-0/doc.txt", "folder-1/doc.txt"}


def test_move_indexed_library_search_document_remains_searchable_and_deletable(
    tmp_path: Path, library_search
) -> None:
    import asyncio

    from deeptutor.tools.rag_tool import rag_search

    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    ids = seed_library(
        kb,
        library_search.fresh_label(),
        {"Folder/book.md": "Synthetic quantum interference evidence for document moves."},
    )
    doc_id = ids["Folder/book.md"]

    with TestClient(_build_app(), headers=auth_headers()) as client:
        moved = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"document_id": doc_id, "dest_folder": "New", "filename": "renamed.md"},
        )
        assert moved.status_code == 200
        assert moved.json() == {
            "status": "ok",
            "document_id": doc_id,
            "path": "New/renamed.md",
        }
        assert (kb / "raw" / "New" / "renamed.md").is_file()
        assert not (kb / "raw" / "Folder" / "book.md").exists()

        opened = client.get(f"/api/knowledge-bases/kb/documents/{doc_id}/file")
        assert opened.status_code == 200
        assert "quantum interference" in opened.text

        preview = client.get(f"/api/knowledge-bases/kb/documents/{doc_id}/preview-text")
        assert preview.status_code == 200
        assert "quantum interference" in preview.text

        found = asyncio.run(rag_search(query="quantum interference", kb_name="kb"))
        assert {source["document_key"] for source in found["sources"]} == {"New/renamed.md"}

        deleted = client.delete(f"/api/knowledge-bases/kb/documents/{doc_id}")
        assert deleted.status_code == 200
        assert deleted.json()["document_id"] == doc_id
        assert not (kb / "raw" / "New" / "renamed.md").exists()

        after = asyncio.run(rag_search(query="quantum interference", kb_name="kb"))
        assert not after["sources"]


def test_move_cannot_bypass_bibliography_with_a_raw_symlink(monkeypatch, tmp_path):
    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    (kb / "raw" / "book.txt").write_text("synthetic", encoding="utf-8")
    (kb / "raw" / "alias.txt").symlink_to("book.txt")
    doc_id = _register_doc(kb, "alias.txt")
    (kb / "doc_meta.json").write_text(
        json.dumps({"book.txt": {"bib": {"title": "Synthetic"}}}),
        encoding="utf-8",
    )
    with TestClient(_build_app()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"document_id": doc_id, "dest_folder": "New"},
        )
    assert response.status_code == 409
    assert (kb / "raw" / "book.txt").read_text(encoding="utf-8") == "synthetic"
    assert not (kb / "raw" / "New").exists()


def test_list_files_preserves_kb_named_default(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "actual-kb",
        {
            "path": "actual-kb",
            "status": "ready",
        },
    )
    _store_entry(
        manager,
        "default",
        {
            "path": "default",
            "status": "ready",
        },
    )
    actual_raw = manager.base_dir / "actual-kb" / "raw"
    actual_raw.mkdir(parents=True)
    (actual_raw / "actual.txt").write_text("hello", encoding="utf-8")
    default_raw = manager.base_dir / "default" / "raw"
    default_raw.mkdir(parents=True)
    (default_raw / "default.txt").write_text("hello", encoding="utf-8")
    _register_doc(default_raw.parent, "default.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/default/files")

    assert response.status_code == 200
    assert response.json()["files"][0]["name"] == "default.txt"


def test_file_preview_text_accepts_default_alias(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "actual-kb",
        {
            "path": "actual-kb",
            "status": "ready",
        },
    )
    kb_dir = manager.base_dir / "actual-kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    target = raw_dir / "notes.txt"
    target.write_text("Synthetic preview text", encoding="utf-8")
    doc_id = _register_doc(kb_dir, "notes.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get(f"/api/knowledge-bases/default/documents/{doc_id}/preview-text")

    assert response.status_code == 200
    assert response.text == "Synthetic preview text"


def test_file_preview_text_is_cut_at_the_limit() -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "actual-kb", {"path": "actual-kb", "status": "ready"})
    kb_dir = manager.base_dir / "actual-kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "long.txt").write_text("a" * 250_000, encoding="utf-8")
    doc_id = _register_doc(kb_dir, "long.txt")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get(f"/api/knowledge-bases/actual-kb/documents/{doc_id}/preview-text")

    assert response.status_code == 200
    assert response.text.count("a") in range(200_000, 200_100)


def test_file_preview_text_returns_422_for_extraction_errors(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        "actual-kb",
        {
            "path": "actual-kb",
            "status": "ready",
        },
    )
    kb_dir = manager.base_dir / "actual-kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "broken.pdf").write_bytes(b"%PDF-1.4\nsynthetic but truncated")
    doc_id = _register_doc(kb_dir, "broken.pdf")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get(f"/api/knowledge-bases/actual-kb/documents/{doc_id}/preview-text")

    assert response.status_code == 422
    assert "broken.pdf" in response.json()["detail"]
