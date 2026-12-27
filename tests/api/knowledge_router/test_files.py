# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._knowledge_router_import import import_knowledge_router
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
    for name in ("kb-a", "kb-b", "kb-c"):
        (manager.base_dir / name).mkdir(parents=True)
        manager.register_knowledge_base(name)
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
        ("get", "/api/knowledge-bases/remote/files/demo.txt", {}),
        ("get", "/api/knowledge-bases/remote/file-preview-text/demo.txt", {}),
        ("delete", "/api/knowledge-bases/remote/files/demo.txt", {}),
        ("post", "/api/knowledge-bases/remote/folders", {"json": {"path": "notes"}}),
        (
            "post",
            "/api/knowledge-bases/remote/files/move",
            {"json": {"source": "demo.txt", "dest_folder": "notes"}},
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


def test_raw_file_download_rejects_traversal(monkeypatch, tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    (manager.base_dir / "secret.txt").write_text("secret", encoding="utf-8")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/kb/files/%2E%2E/secret.txt")

    assert response.status_code == 403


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
    (manager.base_dir / "kb" / "raw" / "book.pdf").write_bytes(_RAW_FILE_BYTES)
    headers = {} if range_header is None else {"Range": range_header}

    response = await _get_with_asgi_client(
        _build_app(), "/api/knowledge-bases/kb/files/book.pdf", headers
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
    (manager.base_dir / "kb" / "raw" / "book.pdf").write_bytes(_RAW_FILE_BYTES)

    response = await _get_with_asgi_client(
        _build_app(),
        "/api/knowledge-bases/kb/files/book.pdf",
        {"Range": "bytes=4096-"},
    )

    assert response.status_code == 416
    assert response.headers["content-range"] == "bytes */4096"
    assert response.content == b""


@pytest.mark.asyncio
async def test_raw_file_range_request_still_rejects_traversal(monkeypatch, tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    (manager.base_dir / "secret.txt").write_text("secret", encoding="utf-8")

    response = await _get_with_asgi_client(
        _build_app(),
        "/api/knowledge-bases/kb/files/%2E%2E/secret.txt",
        {"Range": "bytes=0-1"},
    )

    assert response.status_code == 403
    assert "content-range" not in response.headers


@pytest.mark.asyncio
async def test_raw_file_range_request_missing_file_is_404(monkeypatch, tmp_path: Path) -> None:
    _ready_kb_manager(tmp_path)

    response = await _get_with_asgi_client(
        _build_app(),
        "/api/knowledge-bases/kb/files/missing.pdf",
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
        "/api/knowledge-bases/remote/files/demo.pdf",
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
    raw = manager.base_dir / "kb" / "raw"
    (raw / "demo.txt").write_text("hi", encoding="utf-8")
    (raw / "Papers").mkdir()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"source": "demo.txt", "dest_folder": "Papers"},
        )

    assert response.status_code == 200
    assert response.json()["path"] == "Papers/demo.txt"
    assert (raw / "Papers" / "demo.txt").is_file()
    assert not (raw / "demo.txt").exists()


def test_move_refuses_to_replace_same_named_target_file(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    raw = manager.base_dir / "kb" / "raw"
    (raw / "source.txt").write_text("source contents", encoding="utf-8")
    (raw / "Target").mkdir()
    target = raw / "Target" / "source.txt"
    target.write_text("keep these contents", encoding="utf-8")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"source": "source.txt", "dest_folder": "Target"},
        )

    assert response.status_code == 409
    assert target.read_text(encoding="utf-8") == "keep these contents"
    assert (raw / "source.txt").read_text(encoding="utf-8") == "source contents"


def test_move_refuses_to_put_folder_inside_itself(tmp_path: Path) -> None:
    manager = _ready_kb_manager(tmp_path)
    raw = manager.base_dir / "kb" / "raw"
    source = raw / "Folder"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "note.txt").write_text("keep", encoding="utf-8")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"source": "Folder", "dest_folder": "Folder/nested"},
        )

    assert response.status_code == 400
    assert source.is_dir()
    assert (source / "nested" / "note.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("artifact", ["bib", "fts", "vector", "catalog", "corrupt"])
@pytest.mark.parametrize("source", ["Folder/book.txt", "Folder"])
def test_move_indexed_source_refused_without_mutation(monkeypatch, tmp_path, artifact, source):
    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    raw = kb / "raw"
    (raw / "Folder").mkdir()
    (raw / "Folder" / "book.txt").write_text("synthetic", encoding="utf-8")
    if artifact in {"bib", "corrupt"}:
        (kb / "doc_meta.json").write_text(
            json.dumps({"Folder/book.txt": {"bib": {"title": "Synthetic"}}})
            if artifact == "bib"
            else "{",
            encoding="utf-8",
        )
    else:
        version = kb / "version-1"
        version.mkdir()
        if artifact == "fts":
            from deeptutor.services.rag.pipelines.tm_fts import storage

            conn = storage.create_database(version / storage.DB_FILENAME)
            storage.replace_document(
                conn,
                document_key="Folder/book.txt",
                chunks=[
                    {
                        "document_key": "Folder/book.txt",
                        "source_digest": "a" * 64,
                        "file_name": "book.txt",
                        "locator_kind": "page",
                        "page_index": 0,
                        "page": 1,
                        "content": "synthetic indexed text",
                    }
                ],
            )
            conn.commit()
            conn.close()
        elif artifact == "vector":
            (version / "default__vector_store.json").write_text("{}", encoding="utf-8")
        else:
            (version / "p1b11d_document_catalog_test.json").write_text(
                json.dumps({"document_key": "Folder/book.txt"}),
                encoding="utf-8",
            )
    before = {str(p.relative_to(kb)): p.read_bytes() for p in kb.rglob("*") if p.is_file()}
    with TestClient(_build_app()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"source": source, "dest_folder": "New"},
        )
    assert response.status_code == 409
    assert "move" in response.json()["detail"].lower()
    assert not (raw / "New").exists()
    assert before == {str(p.relative_to(kb)): p.read_bytes() for p in kb.rglob("*") if p.is_file()}


def test_move_cannot_bypass_bibliography_with_a_raw_symlink(monkeypatch, tmp_path):
    manager = _ready_kb_manager(tmp_path)
    kb = manager.base_dir / "kb"
    (kb / "raw" / "book.txt").write_text("synthetic", encoding="utf-8")
    (kb / "raw" / "alias.txt").symlink_to("book.txt")
    (kb / "doc_meta.json").write_text(
        json.dumps({"book.txt": {"bib": {"title": "Synthetic"}}}),
        encoding="utf-8",
    )
    with TestClient(_build_app()) as client:
        response = client.post(
            "/api/knowledge-bases/kb/files/move",
            json={"source": "alias.txt", "dest_folder": "New"},
        )
    assert response.status_code == 409
    assert (kb / "raw" / "book.txt").read_text(encoding="utf-8") == "synthetic"
    assert not (kb / "raw" / "New").exists()


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Authorization resolves the default alias before an exact library name",
)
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
    raw_dir = manager.base_dir / "actual-kb" / "raw"
    raw_dir.mkdir(parents=True)
    target = raw_dir / "notes.txt"
    target.write_text("Synthetic preview text", encoding="utf-8")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/default/file-preview-text/notes.txt")

    assert response.status_code == 200
    assert response.text == "Synthetic preview text"


def test_file_preview_text_is_cut_at_the_limit() -> None:
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(manager, "actual-kb", {"path": "actual-kb", "status": "ready"})
    raw_dir = manager.base_dir / "actual-kb" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "long.txt").write_text("a" * 250_000, encoding="utf-8")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/actual-kb/file-preview-text/long.txt")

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
    raw_dir = manager.base_dir / "actual-kb" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "broken.pdf").write_bytes(b"%PDF-1.4\nsynthetic but truncated")

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.get("/api/knowledge-bases/actual-kb/file-preview-text/broken.pdf")

    assert response.status_code == 422
    assert "broken.pdf" in response.json()["detail"]
