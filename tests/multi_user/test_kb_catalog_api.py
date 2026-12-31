"""HTTP book catalogue: visibility, redaction, facets, pagination, queue merge."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

from fastapi import Depends, FastAPI
import httpx
import pytest

pytestmark = pytest.mark.usefixtures("explicit_admin")

from deeptutor.api.routers import kb_catalog
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.multi_user.models import CurrentUser
from deeptutor.services.kb_catalog.books import DocMetaStore, OcrPageCounts
from deeptutor.services.ocr_incremental import service as ocr_service
from tests._support.document_registry import register_documents
from tests._support.libraries import create_library
from tests._support.library_seed import seed_library

SHA_CALCULUS = "1" * 64
SHA_ALGEBRA = "2" * 64
SHA_FAILED = "3" * 64
SHA_EXCLUDED = "4" * 64
SHA_QUEUED = "5" * 64
SHA_PRIVATE = "6" * 64

BOOK_KEYS = {
    "book_id",
    "kb_id",
    "kb_name",
    "kb_source",
    "path",
    "document_id",
    "file_name",
    "sha256",
    "title",
    "display_label",
    "subtitle",
    "authors",
    "authors_et_al",
    "translators",
    "edition",
    "year",
    "publisher",
    "isbn",
    "kind",
    "language",
    "discipline",
    "size",
    "modified",
    "page_count",
    "has_text_layer",
    "ocr",
    "indexed",
}
OCR_KEYS = {"state", "gap_pages", "updated_at", "error", "attempts"}
LIBRARY_KEYS = {"kb_id", "name", "source", "read_only", "available", "book_count", "ocr"}
LIBRARY_OCR_KEYS = {"done", "partial", "queued", "running", "failed"}


class UserInstaller:
    """Install the request user in the event loop (a thread-pool dependency would lose it)."""

    def __init__(self) -> None:
        self.user: CurrentUser | None = None

    async def __call__(self):
        assert self.user is not None
        token = set_current_user(self.user)
        try:
            yield self.user
        finally:
            reset_current_user(token)


def make_kb(root: Path, name: str, service, documents=None) -> Path:
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from tests._support.libraries import create_library

    kb = root / name
    manager = KnowledgeBaseManager(base_dir=root)
    create_library(manager, name)
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    label = service.fresh_label()
    if documents:
        seed_library(kb, label, documents)
    else:
        write_json(kb / "metadata.json", {"library_search_label": label})
    manager.config["knowledge_bases"][name]["visible_to_students"] = True
    manager._save_config()
    return kb


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name == "doc_meta.json":
        from tests._support.document_metadata import write_document_metadata

        write_document_metadata(path.parent, payload)
        return
    if path.name == "metadata.json" and path.is_file():
        previous = json.loads(path.read_text(encoding="utf-8"))
        library_label = previous.get("library_search_label")
        if library_label:
            payload = {**payload, "library_search_label": library_label}
        document_registry = previous.get("library_search_documents")
        if isinstance(document_registry, dict):
            payload = {**payload, "library_search_documents": document_registry}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def write_queue(state_dir: Path, keys: dict[str, str], rows: list[dict]) -> None:
    files = []
    for row in rows:
        files.append(
            {
                "file_id": row["file_id"],
                "kb_name": keys[row["kb"]],
                "sha256": row["sha256"],
                "name": row["name"],
                "state": row["state"],
                "batch_id": None,
                "enqueued_at": 1.0,
                "updated_at": row.get("updated_at", 2.0),
                "error": row.get("error"),
                "upload_refs": [],
                "attempts": row.get("attempts", 0),
                "has_gaps": row.get("has_gaps", False),
                "gap_pages": row.get("gap_pages", []),
            }
        )
    write_json(
        state_dir / "queue.json",
        {
            "schema": "ocr_queue",
            "version": 2,
            "next_batch_seq": 0,
            "batches": [],
            "files": files,
        },
    )


@pytest.fixture
def catalog(mu_isolated_root, make_user, seed_user, monkeypatch, reset_ocr_service, library_search):
    from deeptutor.multi_user import paths as mu_paths
    from deeptutor.multi_user.knowledge_access import (
        admin_kb_manager,
        current_kb_base_dir,
    )

    reset_ocr_service()
    state_dir = ocr_service.default_state_dir()

    accounts = {"admin": seed_user("admin", role="admin")}
    for username in ("alice", "bob"):
        accounts[username] = seed_user(username)
    alice = make_user(accounts["alice"]["id"], username="alice")
    bob = make_user(accounts["bob"]["id"], username="bob")
    admin = make_user(accounts["admin"]["id"], username="admin", role="admin")
    partner = make_user("partner_support", username="support")

    admin_root = Path(mu_paths.ADMIN_WORKSPACE_ROOT) / "knowledge_bases"
    shared_x = make_kb(
        admin_root,
        "shared-x",
        library_search,
        {
            "calculus.pdf": [
                {"text": f"Synthetic calculus page {page}.", "page_index": page}
                for page in range(400)
            ],
            "algebra.pdf": [
                {"text": f"Synthetic algebra page {page}.", "page_index": page}
                for page in range(512)
            ],
            "calculus.compare.pdf": "Synthetic comparison book.",
        },
    )
    shared_y = make_kb(admin_root, "shared-y", library_search)
    (shared_x / "raw" / "calculus.pdf").write_bytes(b"%PDF-1.4 calculus")
    (shared_x / "raw" / "algebra.pdf").write_bytes(b"%PDF-1.4 algebra")
    (shared_x / "raw" / "calculus.compare.pdf").write_bytes(b"%PDF-1.4 compare")
    (shared_y / "raw" / "failed.pdf").write_bytes(b"%PDF-1.4 failed")
    register_documents(shared_y / "metadata.json", ["failed.pdf"])
    write_json(
        shared_x / "metadata.json",
        {
            "file_hashes": {
                "calculus.pdf": SHA_CALCULUS,
                "algebra.pdf": SHA_ALGEBRA,
                "calculus.compare.pdf": SHA_EXCLUDED,
            }
        },
    )
    write_json(shared_y / "metadata.json", {"file_hashes": {"failed.pdf": SHA_FAILED}})
    write_json(
        shared_x / "doc_meta.json",
        {
            "calculus.pdf": {
                "bib": {
                    "title": "Calculus",
                    "subtitle": "Vol. 1",
                    "authors": [{"name": "Tom Apostol"}],
                    "isbn": "0-306-40615-2",
                    "discipline": "Mathematics",
                    "kind": "book",
                    # The OCR work entry (400) is the measured truth here.
                    "page_count": 999,
                }
            },
            "algebra.pdf": {
                # A stock-built book: the length lives only in the published
                # record, not in the incremental OCR work directory.
                "bib": {
                    "title": "Algebra",
                    "authors": [{"name": "Michael Artin"}],
                    "page_count": 512,
                    "has_text_layer": True,
                },
                "tags": ["deprecated"],
                "upload_refs": [{"file_id": "leak-me", "name": "algebra-private.pdf"}],
            },
            "calculus.compare.pdf": {"bib": {"title": "Calculus Compare"}},
        },
    )
    write_json(
        shared_y / "doc_meta.json",
        {"failed.pdf": {"bib": {"title": "Failed Book", "discipline": "physics"}}},
    )
    write_json(
        state_dir / "work" / SHA_CALCULUS[:16] / "meta.json",
        {"sha256": SHA_CALCULUS, "page_count": 400},
    )
    keys = {"shared-x": "shared-x", "shared-y": "shared-y"}
    write_queue(
        state_dir,
        keys,
        [
            {
                "file_id": "row-calculus",
                "kb": "shared-x",
                "sha256": SHA_CALCULUS,
                "name": "calculus.pdf",
                "state": "ingested",
                "has_gaps": True,
                "gap_pages": [2],
            },
            {
                "file_id": "row-excluded",
                "kb": "shared-x",
                "sha256": SHA_EXCLUDED,
                "name": "calculus.compare.pdf",
                "state": "excluded",
            },
            {
                "file_id": "row-queued",
                "kb": "shared-x",
                "sha256": SHA_QUEUED,
                "name": "new-book.pdf",
                "state": "queued",
            },
            {
                "file_id": "row-failed",
                "kb": "shared-y",
                "sha256": SHA_FAILED,
                "name": "failed.pdf",
                "state": "failed_or_manual",
                "error": "engine failed at /srv/secret/path",
                "attempts": 2,
            },
        ],
    )

    admin_kb_manager().register_linked_kb(
        "vault-private", str(admin_kb_manager().base_dir), "library_search"
    )

    from tests.casdoor_fake import save_grant

    save_grant(
        accounts["alice"]["id"],
        {"knowledge_bases": [{"resource_id": "admin:kb:shared-gone"}]},
    )

    token_alice = set_current_user(alice)
    try:
        alice_root = current_kb_base_dir()
    finally:
        reset_current_user(token_alice)
    alice_kb = make_kb(
        alice_root, "alice-private", library_search, {"mine.pdf": "Synthetic private book."}
    )
    (alice_kb / "raw" / "mine.pdf").write_bytes(b"%PDF-1.4 mine")
    write_json(alice_kb / "metadata.json", {"file_hashes": {"mine.pdf": SHA_PRIVATE}})
    write_json(alice_kb / "doc_meta.json", {"mine.pdf": {"bib": {"title": "My Private Notes"}}})

    token_bob = set_current_user(bob)
    try:
        bob_root = current_kb_base_dir()
    finally:
        reset_current_user(token_bob)
    bob_kb = make_kb(
        bob_root, "bob-private", library_search, {"bob.pdf": "Synthetic private book."}
    )
    (bob_kb / "raw" / "bob.pdf").write_bytes(b"%PDF-1.4 bob")
    write_json(bob_kb / "doc_meta.json", {"bob.pdf": {"bib": {"title": "Bob Only"}}})

    installer = UserInstaller()
    app = FastAPI()
    app.include_router(
        kb_catalog.router, prefix="/api/kb-catalog", dependencies=[Depends(installer)]
    )
    from tests._knowledge_router_import import import_knowledge_router

    app.include_router(
        import_knowledge_router().router, prefix="/api", dependencies=[Depends(installer)]
    )

    # This sandbox cannot join CPython's default-executor threads when an event
    # loop closes, so the endpoint's ``asyncio.to_thread`` hop is replaced with a
    # synchronous shim here. Production keeps the real off-loop read; only the
    # place the synchronous work runs changes.
    async def run_sync(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(kb_catalog, "asyncio", SimpleNamespace(to_thread=run_sync))
    yield SimpleNamespace(
        app=app,
        installer=installer,
        alice=alice,
        bob=bob,
        admin=admin,
        partner=partner,
        state_dir=state_dir,
        root=admin_root,
        tmp=Path(mu_isolated_root),
        service=library_search,
    )
    reset_ocr_service()


async def get(catalog, user, **params):
    catalog.installer.user = user
    transport = httpx.ASGITransport(app=catalog.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/api/kb-catalog/books", params=params)


async def presence(catalog, user, **params):
    catalog.installer.user = user
    transport = httpx.ASGITransport(app=catalog.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/api/kb-catalog/book", params=params)


async def assert_book_opens(catalog, user, row) -> None:
    """A stored book's listed id opens its original bytes for the same reader."""
    catalog.installer.user = user
    transport = httpx.ASGITransport(app=catalog.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        opened = await client.get(
            f"/api/knowledge-bases/{row['kb_id']}/documents/{row['document_id']}/file"
        )
    assert opened.status_code == 200, opened.text
    base = catalog.root if row["kb_source"] == "admin" else user.scope.root / "knowledge_bases"
    assert opened.content == (base / row["kb_name"] / "raw" / row["path"]).read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize("use_old_id", [False, True], ids=["catalogue-id", "old-account-id"])
async def test_own_library_ids_select_the_same_books(catalog, use_old_id):
    old_id = f"account:{catalog.alice.id}:kb:alice-private"
    requested_id = old_id if use_old_id else "user:kb:alice-private"
    from deeptutor.knowledge.document_registry import document_id_for_path

    mine_id = document_id_for_path(
        catalog.alice.scope.root / "knowledge_bases" / "alice-private" / "metadata.json", "mine.pdf"
    )
    expected_book_id = hashlib.sha256(f"{old_id}\0{mine_id}".encode()).hexdigest()[:16]

    response = await get(catalog, catalog.alice, kb=requested_id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert [
        (book["kb_id"], book["book_id"], book["document_id"], book["path"], book["title"])
        for book in body["items"]
    ] == [(old_id, expected_book_id, mine_id, "mine.pdf", "My Private Notes")]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_old_id", [False, True], ids=["catalogue-id", "old-account-id"])
async def test_own_library_ids_open_the_same_book_and_position(catalog, use_old_id):
    old_id = f"account:{catalog.alice.id}:kb:alice-private"
    requested_id = old_id if use_old_id else "user:kb:alice-private"
    from deeptutor.knowledge.document_registry import document_id_for_path

    mine_id = document_id_for_path(
        catalog.alice.scope.root / "knowledge_bases" / "alice-private" / "metadata.json", "mine.pdf"
    )
    expected_book_id = hashlib.sha256(f"{old_id}\0{mine_id}".encode()).hexdigest()[:16]
    response = await presence(catalog, catalog.alice, kb=requested_id, document_id=mine_id)
    assert response.status_code == 200
    body = response.json()
    assert body["present"] is True
    assert body["book"]["kb_id"] == old_id
    assert body["book"]["book_id"] == expected_book_id

    catalog.installer.user = catalog.alice
    transport = httpx.ASGITransport(app=catalog.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        saved = await client.put(
            "/api/kb-catalog/book/position",
            params={"kb": requested_id, "document_id": mine_id},
            json={"page": 1, "read_at": 1000.0},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json() == {"page": 1, "read_at": 1000.0}
        for kb_id in ("user:kb:alice-private", old_id):
            opened = await client.get(
                "/api/kb-catalog/book", params={"kb": kb_id, "document_id": mine_id}
            )
            assert opened.json()["position"] == {"page": 1, "read_at": 1000.0}
        recent = await client.get("/api/kb-catalog/reading")
        assert [(row["book"]["book_id"], row["position"]) for row in recent.json()["books"]] == [
            (expected_book_id, {"page": 1, "read_at": 1000.0})
        ]
        cleared = await client.delete(
            "/api/kb-catalog/book/position",
            params={"kb": old_id, "document_id": mine_id},
        )
        assert cleared.status_code == 204
        assert (await client.get("/api/kb-catalog/reading")).json() == {"books": []}


def titles(payload: dict) -> set[str]:
    return {item["title"] for item in payload["items"]}


def test_course_books_keep_explicit_document_ids_for_same_named_libraries(catalog):
    from deeptutor.learning.course_books import CourseMaterialMigrationRequired
    from deeptutor.learning.course_store import CourseStore
    from deeptutor.learning.storage import LearningStore
    from deeptutor.multi_user.knowledge_access import current_kb_base_dir

    for name in ("shared-x", "shared-y"):
        (catalog.root / name / "raw" / "same.pdf").write_bytes(b"synthetic")
    shared_x_id = register_documents(catalog.root / "shared-x" / "metadata.json", ["same.pdf"])[
        "same.pdf"
    ]
    shared_y_id = register_documents(catalog.root / "shared-y" / "metadata.json", ["same.pdf"])[
        "same.pdf"
    ]
    token = set_current_user(catalog.alice)
    try:
        private = current_kb_base_dir() / "alice-private" / "raw"
        (private / "unique.pdf").write_bytes(b"synthetic")
        (private / "only-alice.pdf").write_bytes(b"synthetic")
    finally:
        reset_current_user(token)
    token = set_current_user(catalog.bob)
    try:
        private = current_kb_base_dir() / "bob-private" / "raw"
        (private / "unique.pdf").write_bytes(b"synthetic")
        bob_unique_id = register_documents(
            current_kb_base_dir() / "bob-private" / "metadata.json", ["unique.pdf"]
        )["unique.pdf"]
        store = CourseStore(LearningStore(catalog.tmp / "synthetic-learning"))
        for legacy in (
            ["same.pdf", "unique.pdf", "only-alice.pdf"],
            [{"kb_name": "user:kb:bob-private", "document_key": "unique.pdf"}],
        ):
            with pytest.raises(CourseMaterialMigrationRequired, match="document_id migration"):
                store.create_course(
                    canonical_name="Synthetic",
                    discipline="math",
                    user_id=catalog.bob.id,
                    books=legacy,
                )
            assert store.list_courses() == []
        course, _, _ = store.create_course(
            canonical_name="Synthetic",
            discipline="math",
            user_id=catalog.bob.id,
            books=[
                {"kb_name": "admin:kb:shared-x", "document_id": shared_x_id},
                {"kb_name": "admin:kb:shared-y", "document_id": shared_y_id},
                {"kb_name": "user:kb:bob-private", "document_id": bob_unique_id},
            ],
        )
        books = store.get_course(course.course_id).model_dump()["books"]
        assert books == [
            {"kb_name": "admin:kb:shared-x", "document_id": shared_x_id, "unresolved": False},
            {"kb_name": "admin:kb:shared-y", "document_id": shared_y_id, "unresolved": False},
            {"kb_name": "user:kb:bob-private", "document_id": bob_unique_id, "unresolved": False},
        ]
    finally:
        reset_current_user(token)


@pytest.mark.asyncio
async def test_book_presence_answers_for_a_listed_and_an_absent_document(catalog) -> None:
    listed = await presence(
        catalog,
        catalog.admin,
        kb="admin:kb:shared-x",
        document_id=document_id_for_path(
            catalog.root / "shared-x" / "metadata.json", "calculus.pdf"
        ),
    )
    assert listed.status_code == 200
    row = listed.json().pop("book")
    assert row["title"] == "Calculus"
    assert listed.json() == {
        "document_id": row["document_id"],
        "present": True,
        "book": row,
        "position": None,
    }

    queued = await presence(
        catalog,
        catalog.admin,
        kb="admin:kb:shared-x",
        document_id="queued-doc-id",
    )
    assert queued.status_code == 200
    assert queued.json()["document_id"] == "queued-doc-id"
    assert queued.json()["present"] is False
    assert queued.json()["book"] is None

    deleted = await presence(
        catalog,
        catalog.admin,
        kb="admin:kb:shared-x",
        document_id="deleted-doc-id",
    )
    assert deleted.status_code == 200
    assert deleted.json() == {
        "document_id": "deleted-doc-id",
        "present": False,
        "book": None,
        "position": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("target_exists", [True, False], ids=["existing", "broken"])
async def test_book_catalog_does_not_list_a_file_symlinked_from_outside(
    catalog, target_exists: bool
) -> None:
    if target_exists:
        (catalog.tmp / "outside.pdf").write_bytes(b"synthetic outside file")
    (catalog.root / "shared-x" / "raw" / "inside-link.pdf").symlink_to(catalog.tmp / "outside.pdf")

    response = await get(catalog, catalog.admin, kb="admin:kb:shared-x")

    assert response.status_code == 200
    assert "inside-link.pdf" not in {item["path"] for item in response.json()["items"]}


@pytest.mark.asyncio
async def test_book_catalog_lists_a_file_symlinked_from_inside(catalog) -> None:
    raw = catalog.root / "shared-x" / "raw"
    (raw / "calculus-link.pdf").symlink_to("calculus.pdf")
    register_documents(raw.parent / "metadata.json", ["calculus-link.pdf"])

    response = await get(catalog, catalog.admin, kb="admin:kb:shared-x")

    assert response.status_code == 200
    assert "calculus-link.pdf" in {item["path"] for item in response.json()["items"]}


@pytest.mark.asyncio
async def test_book_presence_hides_another_users_private_book(catalog) -> None:
    bob_id = document_id_for_path(
        catalog.bob.scope.root / "knowledge_bases" / "bob-private" / "metadata.json", "bob.pdf"
    )
    listed = await presence(
        catalog,
        catalog.bob,
        kb="user:kb:bob-private",
        document_id=bob_id,
    )
    assert listed.status_code == 200
    assert listed.json()["present"] is True

    hidden = await presence(
        catalog,
        catalog.alice,
        kb="user:kb:bob-private",
        document_id=bob_id,
    )
    assert hidden.status_code == 200
    assert hidden.json()["present"] is False
    assert hidden.json()["book"] is None


@pytest.mark.asyncio
async def test_book_presence_reads_one_document_without_assembling_the_library(
    catalog, monkeypatch
) -> None:
    from deeptutor.services.kb_catalog import books
    from deeptutor.services.kb_catalog.books import BookCatalog, OcrQueue

    def forbidden(*_args, **_kwargs):
        raise AssertionError("book presence must not assemble the catalogue")

    monkeypatch.setattr(books, "iter_kb_documents", forbidden)
    monkeypatch.setattr(BookCatalog, "_libraries", forbidden)
    monkeypatch.setattr(BookCatalog, "_items", forbidden)
    monkeypatch.setattr(OcrQueue, "snapshot_all", forbidden)

    raw = await presence(
        catalog,
        catalog.admin,
        kb="admin:kb:shared-x",
        document_id=document_id_for_path(
            catalog.root / "shared-x" / "metadata.json", "calculus.pdf"
        ),
    )
    assert raw.json()["present"] is True

    queued = await presence(
        catalog,
        catalog.admin,
        kb="admin:kb:shared-x",
        document_id="queued-doc-id",
    )
    assert queued.json()["present"] is False


async def assert_same_rows(catalog, user) -> dict[str, dict]:
    """Every listed book, asked for alone, is the row the listing carries."""
    rows = {}
    for row in (await get(catalog, user, limit=200)).json()["items"]:
        key = row["path"] or row["file_name"]
        if row["document_id"]:
            alone = await presence(catalog, user, kb=row["kb_id"], document_id=row["document_id"])
            assert alone.status_code == 200
            assert alone.json()["book"] == row
        rows[key] = row
    return rows


@pytest.mark.asyncio
async def test_one_book_is_the_row_the_listing_carries(catalog) -> None:
    (catalog.root / "shared-x" / "raw" / "Plain Notes.pdf").write_bytes(b"%PDF-1.4 plain")
    register_documents(catalog.root / "shared-x" / "metadata.json", ["Plain Notes.pdf"])
    for user in (catalog.admin, catalog.alice, catalog.bob):
        rows = await assert_same_rows(catalog, user)
        assert set(rows["calculus.pdf"]) == BOOK_KEYS
        await assert_book_opens(catalog, user, rows["calculus.pdf"])
        # Still in the queue: not a library document yet, so it has no key of its own.
        assert rows["new-book.pdf"]["document_id"] is None
        assert rows["new-book.pdf"]["document_id"] is None
        assert rows["new-book.pdf"]["ocr"]["state"] == "queued"
        # Nobody has recorded anything about this one but its file name.
        assert rows["Plain Notes.pdf"]["title"] == "Plain Notes"
        assert rows["Plain Notes.pdf"]["authors"] == []
        assert rows["Plain Notes.pdf"]["page_count"] is None
        details = [rows["failed.pdf"]["ocr"][name] for name in ("error", "attempts")]
        assert details == (
            ["engine failed at /srv/secret/path", 2] if user is catalog.admin else [None, None]
        )


@pytest.mark.asyncio
async def test_one_book_of_several_sharing_a_queue_row_is_still_the_listed_row(
    catalog, reset_ocr_service
) -> None:
    raw = catalog.root / "shared-x" / "raw"
    copies = ["again.pdf", "folder/again.pdf", "folder/deep/other.pdf", "zoo.pdf"]
    for name in copies:
        (raw / name).parent.mkdir(parents=True, exist_ok=True)
        (raw / name).write_bytes(b"%PDF-1.4 copy")
    register_documents(raw.parent / "metadata.json", copies)
    write_json(
        raw.parent / "metadata.json",
        {
            "file_hashes": {
                "calculus.pdf": SHA_CALCULUS,
                "folder/deep/other.pdf": SHA_QUEUED,
                "folder/again.pdf": SHA_ALGEBRA,
                "zoo.pdf": SHA_QUEUED,
            }
        },
    )
    rows = [
        ("by-sha", SHA_QUEUED, "again.pdf", "queued", 3.0),
        ("by-name", SHA_FAILED, "again.pdf", "failed_or_manual", 4.0),
        ("older", SHA_FAILED, "waiting.pdf", "queued", 1.0),
        ("newer", SHA_FAILED, "waiting again.pdf", "queued", 5.0),
        ("own", SHA_CALCULUS, "calculus.pdf", "ingested", 2.0),
    ]
    write_queue(
        catalog.state_dir,
        {"shared-x": "shared-x"},
        [
            {
                "file_id": i,
                "kb": "shared-x",
                "sha256": sha,
                "name": n,
                "state": st,
                "updated_at": at,
            }
            for i, sha, n, st, at in rows
        ],
    )
    reset_ocr_service()
    listed = await assert_same_rows(catalog, catalog.admin)
    # One upload belongs to one file, the first the listing meets.
    states = {name: listed[name]["ocr"]["state"] for name in copies}
    assert states["zoo.pdf"] == "queued"
    assert states["folder/deep/other.pdf"] == "done"


@pytest.mark.asyncio
async def test_service_read_keeps_page_locations_without_catalogue_metadata(catalog) -> None:
    from deeptutor.services.rag.library_search_client import from_env

    kb = catalog.root / "shared-x"
    label = catalog.service.fresh_label()
    metadata = json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    metadata["library_search_label"] = label
    (kb / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    document_ids = await asyncio.to_thread(
        seed_library,
        kb,
        label,
        {
            "service-pages.pdf": {
                "passages": [
                    {
                        "text": f"Synthetic algebra page {page}.",
                        "page_index": page,
                        "page": page + 1,
                        "page_label": str(page + 1),
                    }
                    for page in range(31)
                ],
            }
        },
    )
    response = await from_env().read(
        {
            "schema_version": "lib.read.v1",
            "kind": "document_passages",
            "library_id": label,
            "document_key": document_ids["service-pages.pdf"],
            "limit": 500,
        }
    )

    assert len(response["passages"]) == 31
    assert max(row["passage"]["page"] for row in response["passages"]) == 31


@pytest.mark.asyncio
@pytest.mark.parametrize("page_count", [31, 321])
async def test_catalogue_uses_indexed_pages_when_book_metadata_has_no_length(
    catalog, page_count: int
) -> None:
    kb = catalog.root / "shared-x"
    label = catalog.service.fresh_label()
    metadata = json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    book_meta = json.loads((kb / "doc_meta.json").read_text(encoding="utf-8"))
    algebra_id = document_id_for_path(kb / "metadata.json", "algebra.pdf")
    del book_meta[algebra_id]["bib"]["page_count"]
    (kb / "doc_meta.json").write_text(json.dumps(book_meta), encoding="utf-8")

    rows = await assert_same_rows(catalog, catalog.alice)
    assert rows["algebra.pdf"]["page_count"] is None
    assert rows["calculus.pdf"]["page_count"] == 400

    metadata["library_search_label"] = label
    (kb / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    await asyncio.to_thread(
        seed_library,
        kb,
        label,
        {
            "algebra.pdf": {
                "source_digest": SHA_ALGEBRA,
                "passages": [
                    {
                        "text": f"Synthetic algebra page {page}.",
                        "page_index": page,
                        "page": page + 1,
                        "page_label": str(page + 1),
                    }
                    for page in range(page_count)
                ],
            }
        },
    )
    register_documents(
        kb / "metadata.json",
        ["calculus.pdf", "algebra.pdf", "calculus.compare.pdf"],
    )
    metadata = json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    metadata["file_hashes"] = {"algebra.pdf": SHA_ALGEBRA}
    write_json(kb / "metadata.json", metadata)

    rows = await assert_same_rows(catalog, catalog.alice)

    assert rows["algebra.pdf"]["page_count"] == page_count

    next_label = catalog.service.fresh_label()
    metadata["library_search_label"] = next_label
    (kb / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    await asyncio.to_thread(
        seed_library,
        kb,
        next_label,
        {
            "algebra.pdf": {
                "source_digest": SHA_PRIVATE,
                "passages": [
                    {
                        "text": f"Synthetic replacement page {page}.",
                        "page_index": page,
                        "page": page + 1,
                        "page_label": str(page + 1),
                    }
                    for page in range(5)
                ],
            }
        },
    )
    register_documents(
        kb / "metadata.json",
        ["calculus.pdf", "algebra.pdf", "calculus.compare.pdf"],
    )
    metadata = json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    metadata["file_hashes"] = {"algebra.pdf": SHA_ALGEBRA}
    write_json(kb / "metadata.json", metadata)
    rows = await assert_same_rows(catalog, catalog.alice)
    assert rows["algebra.pdf"]["page_count"] is None


@pytest.mark.asyncio
async def test_catalogue_repeatedly_returns_known_book_lengths(catalog) -> None:
    async def page_count() -> int | None:
        payload = (await get(catalog, catalog.alice)).json()
        return next(item["page_count"] for item in payload["items"] if item["title"] == "Algebra")

    assert [await page_count() for _ in range(3)] == [512, 512, 512]


@pytest.mark.asyncio
async def test_an_excluded_book_is_shown_alone_to_an_administrator_only(catalog) -> None:
    asked = {
        "kb": "admin:kb:shared-x",
        "document_id": document_id_for_path(
            catalog.root / "shared-x" / "metadata.json", "calculus.compare.pdf"
        ),
    }
    seen = (await presence(catalog, catalog.admin, **asked)).json()
    assert seen["book"]["ocr"]["state"] == "excluded"
    hidden = (await presence(catalog, catalog.alice, **asked)).json()
    assert (hidden["present"], hidden["book"]) == (False, None)


@pytest.mark.asyncio
async def test_a_deleted_book_and_a_hidden_library_answer_alike(catalog) -> None:
    (catalog.root / "shared-x" / "raw" / "algebra.pdf").unlink()
    for kb, key in (
        ("admin:kb:shared-x", "algebra.pdf"),
        ("user:kb:bob-private", "bob.pdf"),
        ("user:kb:never-existed", "bob.pdf"),
    ):
        document_id = (
            document_id_for_path(catalog.root / "shared-x" / "metadata.json", key)
            if kb == "admin:kb:shared-x"
            else "unavailable-id"
        )
        reply = await presence(catalog, catalog.alice, kb=kb, document_id=document_id)
        assert reply.status_code == 200
        assert reply.json() == {
            "document_id": document_id,
            "present": False,
            "book": None,
            "position": None,
        }


@pytest.mark.asyncio
async def test_each_of_two_waiting_uploads_of_one_name_is_found_in_its_folder(
    catalog, reset_ocr_service
) -> None:
    uploads = {"x/a.pdf": (SHA_QUEUED, 1.0), "y/a.pdf": (SHA_PRIVATE, 5.0)}
    write_queue(
        catalog.state_dir,
        {"shared-x": "shared-x"},
        [
            {
                "file_id": key[0],
                "kb": "shared-x",
                "sha256": sha,
                "name": key,
                "state": "queued",
                "updated_at": at,
            }
            for key, (sha, at) in uploads.items()
        ],
    )
    reset_ocr_service()
    for key, (sha, _at) in uploads.items():
        reply = await presence(
            catalog, catalog.admin, kb="admin:kb:shared-x", document_id=f"unregistered-{key}"
        )
        assert reply.json()["present"] is False
        assert reply.json()["book"] is None


@pytest.mark.asyncio
async def test_another_accounts_library_is_not_mistaken_for_my_own_of_that_name(catalog) -> None:
    from deeptutor.multi_user.knowledge_access import current_kb_base_dir

    token = set_current_user(catalog.alice)
    try:
        mine = make_kb(
            current_kb_base_dir(),
            "bob-private",
            catalog.service,
        )
    finally:
        reset_current_user(token)
    (mine / "raw" / "bob.pdf").write_bytes(b"%PDF-1.4 alice")
    register_documents(mine / "metadata.json", ["bob.pdf"])
    asked = {"document_id": document_id_for_path(mine / "metadata.json", "bob.pdf")}
    own = await presence(catalog, catalog.alice, kb="user:kb:bob-private", **asked)
    assert own.json()["present"] is True
    his = f"account:{catalog.bob.id}:kb:bob-private"
    reply = await presence(catalog, catalog.alice, kb=his, **asked)
    assert (reply.json()["present"], reply.json()["book"]) == (False, None)
    listing = await get(catalog, catalog.alice, kb=his)
    assert listing.status_code == 404
    assert listing.json() == {"detail": "Knowledge base not found"}


@pytest.mark.asyncio
async def test_book_presence_is_absent_for_an_unavailable_library(catalog) -> None:
    response = await presence(
        catalog,
        catalog.alice,
        kb="admin:kb:shared-gone",
        document_id="gone-doc-id",
    )
    assert response.status_code == 200
    assert response.json()["present"] is False


@pytest.mark.asyncio
async def test_admin_sees_every_own_book_with_ocr_details(catalog) -> None:
    response = await get(catalog, catalog.admin)
    assert response.status_code == 200
    payload = response.json()
    assert {"Calculus", "Algebra", "Failed Book"} <= titles(payload)

    calculus = next(item for item in payload["items"] if item["title"] == "Calculus")
    assert calculus["path"] == "calculus.pdf"
    assert calculus["sha256"] == SHA_CALCULUS
    assert calculus["ocr"]["state"] == "partial"
    assert calculus["ocr"]["gap_pages"] == [2]
    assert calculus["page_count"] == 400
    assert calculus["authors"] == ["Tom Apostol"]
    assert calculus["discipline"] == "math"
    assert calculus["isbn"] == "0-306-40615-2"

    algebra = next(item for item in payload["items"] if item["title"] == "Algebra")
    assert algebra["ocr"]["state"] == "done"
    assert algebra["page_count"] == 512
    assert algebra["has_text_layer"] is True

    failed = next(item for item in payload["items"] if item["title"] == "Failed Book")
    assert failed["ocr"]["state"] == "failed"
    assert failed["ocr"]["error"] == "engine failed at /srv/secret/path"
    assert failed["ocr"]["attempts"] == 2

    states = {item["ocr"]["state"] for item in payload["items"]}
    assert "excluded" in states
    assert "queued" in states
    assert "My Private Notes" not in titles(payload)
    assert "vault-private" not in {library["name"] for library in payload["libraries"]}


@pytest.mark.asyncio
async def test_an_administrator_may_write_to_the_shared_libraries(catalog) -> None:
    payload = (await get(catalog, catalog.admin)).json()
    writable = {lib["kb_id"] for lib in payload["libraries"] if not lib["read_only"]}
    assert {"admin:kb:shared-x", "admin:kb:shared-y"} <= writable


@pytest.mark.asyncio
async def test_regular_user_reads_shared_libraries_without_error_details(catalog) -> None:
    response = await get(catalog, catalog.alice)
    assert response.status_code == 200
    payload = response.json()
    text = response.text

    assert {"Calculus", "Algebra", "Failed Book", "My Private Notes"} <= titles(payload)
    assert "Bob Only" not in titles(payload)
    assert "vault-private" not in {library["name"] for library in payload["libraries"]}
    assert not any(item["ocr"]["state"] == "excluded" for item in payload["items"])
    for item in payload["items"]:
        assert item["ocr"]["error"] is None
        assert item["ocr"]["attempts"] is None

    # A grant cannot expose a library whose owner metadata is unavailable.
    assert "admin:kb:shared-gone" not in {lib["kb_id"] for lib in payload["libraries"]}
    shared_x = next(lib for lib in payload["libraries"] if lib["kb_id"] == "admin:kb:shared-x")
    assert shared_x["read_only"] is True
    assert shared_x["ocr"]["done"] == 1
    assert shared_x["ocr"]["partial"] == 1
    assert shared_x["ocr"]["queued"] == 1

    # Key whitelist: nothing outside the declared contract, no absolute path,
    # no upload refs / tags / sources of any kind.
    assert set(payload) == {"total", "offset", "limit", "items", "libraries", "disciplines"}
    for item in payload["items"]:
        assert set(item) == BOOK_KEYS
        assert set(item["ocr"]) == OCR_KEYS
        if item["document_id"] is not None:
            await assert_book_opens(catalog, catalog.alice, item)
        else:
            assert item["document_id"] is None
    for library in payload["libraries"]:
        assert set(library) == LIBRARY_KEYS
        assert set(library["ocr"]) == LIBRARY_OCR_KEYS
    for row in payload["disciplines"]:
        assert set(row) == {"value", "count"}
    assert str(catalog.tmp) not in text
    assert "leak-me" not in text
    assert "algebra-private.pdf" not in text
    assert "/srv/secret/path" not in text


@pytest.mark.asyncio
async def test_excluded_raw_document_stays_admin_only(catalog) -> None:
    """An excluded ``.compare.pdf`` still on disk must not read as ``done`` to a student."""
    admin_payload = (await get(catalog, catalog.admin)).json()
    excluded = [item for item in admin_payload["items"] if item["path"] == "calculus.compare.pdf"]
    assert len(excluded) == 1  # the queue row and the raw document are one book
    assert excluded[0]["ocr"]["state"] == "excluded"
    assert excluded[0]["title"] == "Calculus Compare"

    student_payload = (await get(catalog, catalog.alice)).json()
    assert not [item for item in student_payload["items"] if item["path"] == "calculus.compare.pdf"]
    assert "Calculus Compare" not in titles(student_payload)
    assert all(item["ocr"]["state"] != "excluded" for item in student_payload["items"])


@pytest.mark.asyncio
async def test_unknown_and_invisible_library_share_one_404(catalog) -> None:
    invisible = await get(catalog, catalog.alice, kb="user:kb:bob-private")
    missing = await get(catalog, catalog.alice, kb="admin:kb:no-such-library")
    internal = await get(catalog, catalog.alice, kb="admin:kb:vault-private")
    assert invisible.status_code == missing.status_code == internal.status_code == 404
    assert invisible.json() == missing.json() == internal.json()

    visible = await get(catalog, catalog.alice, kb="admin:kb:shared-y")
    assert visible.status_code == 200
    assert titles(visible.json()) == {"Failed Book"}


def library(payload: dict, name: str) -> dict:
    (found,) = [row for row in payload["libraries"] if row["name"] == name]
    return found


def fail_to_open(monkeypatch, name: str, error: Exception) -> None:
    from deeptutor.access import knowledge

    real = knowledge.resolve_kb

    def resolve(ref, **kwargs):
        if ref.endswith(f":{name}"):
            raise error
        return real(ref, **kwargs)

    monkeypatch.setattr(knowledge, "resolve_kb", resolve)


@pytest.mark.parametrize("name", ["shared-x", "alice-private"])
@pytest.mark.parametrize("error", [OSError("disk"), ValueError("damaged records")])
@pytest.mark.asyncio
async def test_a_library_that_cannot_be_opened_is_listed_as_unavailable(
    catalog, monkeypatch, name, error
) -> None:
    before = (await get(catalog, catalog.alice)).json()
    fail_to_open(monkeypatch, name, error)
    response = await get(catalog, catalog.alice)
    assert response.status_code == 200
    after = response.json()
    assert [row["kb_id"] for row in after["libraries"]] == [
        row["kb_id"] for row in before["libraries"]
    ]
    broken = library(after, name)
    assert (broken["available"], broken["book_count"]) == (False, 0)
    assert broken["source"] == library(before, name)["source"]
    assert broken["read_only"] == library(before, name)["read_only"]
    assert library(after, "shared-y") == library(before, "shared-y")
    # Selecting it is not an unknown library.
    chosen = await get(catalog, catalog.alice, kb=broken["kb_id"])
    assert (chosen.status_code, chosen.json()["total"]) == (200, 0)


@pytest.mark.asyncio
async def test_a_library_with_an_unreadable_entry_is_listed_as_unavailable(
    catalog, monkeypatch
) -> None:
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    real = KnowledgeBaseManager.get_kb_entry

    def entry(self, name):
        if name == "shared-x":
            raise ValueError("Invalid knowledge entry")
        return real(self, name)

    monkeypatch.setattr(KnowledgeBaseManager, "get_kb_entry", entry)
    payload = (await get(catalog, catalog.alice)).json()
    assert library(payload, "shared-x")["available"] is False
    assert library(payload, "shared-y")["available"] is True


@pytest.mark.asyncio
async def test_a_library_with_unregistered_documents_does_not_hide_other_books(
    catalog, caplog
) -> None:
    broken = make_kb(catalog.root, "unregistered", catalog.service)
    (broken / "raw" / "legacy.pdf").write_bytes(b"%PDF-1.4 synthetic legacy")

    payload = (await get(catalog, catalog.admin)).json()

    assert library(payload, "unregistered")["available"] is False
    assert library(payload, "unregistered")["book_count"] == 0
    assert "Calculus" in titles(payload)
    assert "document id migration" in caplog.text


@pytest.mark.parametrize("problem", ["folder gone", "documents unreadable"])
@pytest.mark.asyncio
async def test_a_library_whose_files_cannot_be_read_is_not_shown_as_empty(
    catalog, monkeypatch, problem
) -> None:
    from deeptutor.access import knowledge

    if problem == "folder gone":
        real = knowledge.manager_for_resource

        def manager(resource):
            found = real(resource)
            if resource.name == "shared-x":
                (catalog.root / "shared-x").rename(catalog.tmp / "away")
            return found

        monkeypatch.setattr(knowledge, "manager_for_resource", manager)
    else:
        raw = catalog.root / "shared-x" / "raw"
        real_scandir = os.scandir

        def scandir(path="."):
            if Path(path) == raw:
                raise PermissionError("Synthetic unreadable folder")
            return real_scandir(path)

        monkeypatch.setattr(os, "scandir", scandir)
    payload = (await get(catalog, catalog.alice)).json()
    broken = library(payload, "shared-x")
    assert (broken["available"], broken["book_count"]) == (False, 0)
    assert "Calculus" not in titles(payload)
    assert "Failed Book" in titles(payload)


@pytest.mark.asyncio
async def test_an_empty_library_stays_available(catalog) -> None:
    (make_kb(catalog.root, "new", catalog.service) / "raw").rmdir()
    row = library((await get(catalog, catalog.admin)).json(), "new")
    assert (row["available"], row["book_count"]) == (True, 0)


@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.asyncio
async def test_a_library_that_is_denied_or_deleted_is_not_listed(
    catalog, monkeypatch, status
) -> None:
    fail_to_open(monkeypatch, "shared-x", AccessError(status, "no"))
    payload = (await get(catalog, catalog.alice)).json()
    assert "shared-x" not in {row["name"] for row in payload["libraries"]}
    assert (await get(catalog, catalog.alice, kb="admin:kb:shared-x")).status_code == 404


@pytest.mark.parametrize("asked", ["the list", "one library"])
@pytest.mark.asyncio
async def test_the_catalogue_is_retryable_while_access_is_undecided(
    catalog, monkeypatch, asked
) -> None:
    from deeptutor.access import knowledge
    from deeptutor.api.main import access_error_handler

    catalog.app.add_exception_handler(AccessError, access_error_handler)
    busy = AccessError(503, "Access check is busy; retry shortly")
    if asked == "the list":

        def listing():
            raise busy

        monkeypatch.setattr(knowledge, "list_visible_knowledge_bases", listing)
    else:
        fail_to_open(monkeypatch, "shared-x", busy)
    response = await get(catalog, catalog.alice)
    assert (response.status_code, response.headers["Retry-After"]) == (503, "1")


@pytest.mark.asyncio
async def test_queue_only_upload_is_listed_without_a_document_id(catalog) -> None:
    response = await get(catalog, catalog.alice, q="new book")
    assert response.status_code == 200
    items = [item for item in response.json()["items"] if item["file_name"] == "new-book.pdf"]
    assert items and items[0]["document_id"] is None
    assert items[0]["ocr"]["state"] == "queued"


@pytest.mark.asyncio
async def test_book_digest_reaches_readers(catalog) -> None:
    """The page joins queue rows to books by ``sha256``."""
    payload = (await get(catalog, catalog.alice)).json()
    books = {item["path"]: item for item in payload["items"] if item["document_id"]}
    assert books["calculus.pdf"]["sha256"] == SHA_CALCULUS
    assert books["failed.pdf"]["sha256"] == SHA_FAILED
    assert books["mine.pdf"]["sha256"] == SHA_PRIVATE

    # A queued upload has no document yet: its digest comes from the queue row.
    pending = next(item for item in payload["items"] if item["file_name"] == "new-book.pdf")
    assert pending["document_id"] is None
    assert pending["sha256"] == SHA_QUEUED

    # A digest is a hex string for every reader; it never doubles as a path.
    for item in payload["items"]:
        digest = item["sha256"]
        assert digest is None or (len(digest) == 64 and "/" not in digest)

    admin_payload = (await get(catalog, catalog.admin)).json()
    excluded = next(
        item for item in admin_payload["items"] if item["path"] == "calculus.compare.pdf"
    )
    assert excluded["sha256"] == SHA_EXCLUDED


@pytest.mark.asyncio
async def test_pagination_limits_and_query_validation(catalog) -> None:
    assert (await get(catalog, catalog.alice, limit=201)).status_code == 422
    assert (await get(catalog, catalog.alice, q="x" * 201)).status_code == 422
    assert (await get(catalog, catalog.alice, offset=-1)).status_code == 422

    page = (await get(catalog, catalog.alice, limit=1, offset=1)).json()
    assert page["limit"] == 1 and page["offset"] == 1
    assert len(page["items"]) == 1
    assert page["total"] >= 2


@pytest.mark.asyncio
async def test_facets_follow_search_but_library_counts_do_not(catalog) -> None:
    full = (await get(catalog, catalog.alice, kb=["admin:kb:shared-x"])).json()
    searched = (await get(catalog, catalog.alice, kb=["admin:kb:shared-x"], q="calculus")).json()

    assert full["libraries"] == searched["libraries"]
    values = {row["value"] for row in searched["disciplines"]}
    assert values == {"math"}
    assert {"math", "unknown"} <= {row["value"] for row in full["disciplines"]}
    assert titles(searched) == {"Calculus"}


@pytest.mark.asyncio
async def test_request_reads_no_book_content_and_caches_doc_meta(catalog, monkeypatch) -> None:
    """600 books: no raw-file content read, no sha streaming, one doc_meta parse."""
    from deeptutor.services.ocr_incremental import kb_hashes

    shared = catalog.root / "shared-bulk"
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    manager = KnowledgeBaseManager(base_dir=catalog.root)
    create_library(manager, "shared-bulk")
    (shared / "raw").mkdir(parents=True, exist_ok=True)
    write_json(
        shared / "metadata.json",
        {"library_search_label": catalog.service.fresh_label()},
    )
    manager.config["knowledge_bases"]["shared-bulk"]["visible_to_students"] = True
    manager._save_config()
    entries = {}
    hashes = {}
    for index in range(600):
        name = f"book-{index:03d}.pdf"
        (shared / "raw" / name).write_bytes(b"%PDF-1.4 bulk")
        sha = hashlib.sha256(name.encode()).hexdigest()
        hashes[name] = sha
        entries[name] = {"bib": {"title": f"Bulk Book {index:03d}", "discipline": "cs"}}
    register_documents(shared / "metadata.json", list(hashes))
    write_json(shared / "metadata.json", {"file_hashes": hashes})
    write_json(shared / "doc_meta.json", entries)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("a request path must not hash or read raw content")

    monkeypatch.setattr(kb_hashes, "stream_sha256", forbidden)
    raw_root = (shared / "raw").resolve()
    original_open = Path.open
    original_read_text = Path.read_text
    doc_meta_reads = {"count": 0}

    def guarded_open(self, *args, **kwargs):
        if Path(self).resolve().is_relative_to(raw_root):
            forbidden()
        return original_open(self, *args, **kwargs)

    def counting_read_text(self, *args, **kwargs):
        if Path(self).name == "doc_meta.json":
            doc_meta_reads["count"] += 1
        if Path(self).resolve().is_relative_to(raw_root):
            forbidden()
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(Path, "read_text", counting_read_text)

    # One queue snapshot per request (not per library): ``list_files`` is called
    # once, with ``kb_name=None``, and the rows are split in memory.
    from deeptutor.services.ocr_incremental.queue import IncrementalQueue

    queue_calls: list = []
    original_list_files = IncrementalQueue.list_files

    def counting_list_files(self, kb_name=None):
        queue_calls.append(kb_name)
        return original_list_files(self, kb_name)

    monkeypatch.setattr(IncrementalQueue, "list_files", counting_list_files)

    # The shared-library set is memoised: the admin catalog is listed a bounded
    # number of times per request, not once per resolved library.
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    admin_root = catalog.root.resolve()
    admin_list_calls = {"n": 0}
    original_list = KnowledgeBaseManager.list_knowledge_bases

    def counting_list(self):
        if Path(self.base_dir).resolve() == admin_root:
            admin_list_calls["n"] += 1
        return original_list(self)

    monkeypatch.setattr(KnowledgeBaseManager, "list_knowledge_bases", counting_list)

    started = time.perf_counter()
    response = await get(catalog, catalog.alice)
    elapsed = time.perf_counter() - started
    assert response.status_code == 200
    bulk = next(lib for lib in response.json()["libraries"] if lib["name"] == "shared-bulk")
    assert bulk["book_count"] == 600
    first = doc_meta_reads["count"]
    assert first >= 1
    assert queue_calls == [None]  # one whole-queue read, grouped in memory
    cold_admin_lists = admin_list_calls["n"]
    assert cold_admin_lists <= 2

    queue_calls.clear()
    admin_list_calls["n"] = 0
    started = time.perf_counter()
    again = await get(catalog, catalog.alice)
    warm_elapsed = time.perf_counter() - started
    assert again.status_code == 200
    assert doc_meta_reads["count"] == first  # cache hit: no second parse
    assert queue_calls == [None]  # still one snapshot on the warm request
    assert admin_list_calls["n"] <= 2  # memoised, not per-library
    print(
        f"\nkb-catalog 600 books: cold={elapsed * 1000:.0f} ms warm={warm_elapsed * 1000:.0f} ms"
        f" admin-lists cold={cold_admin_lists} warm={admin_list_calls['n']}"
    )
