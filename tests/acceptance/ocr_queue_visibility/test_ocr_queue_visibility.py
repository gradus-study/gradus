"""OCR queue and review APIs: what a reader sees of a library they may open.

Library access stays with ``multi_user.knowledge_access`` (default-visible
shared library readable, flag-off one refused).  A non-admin reading a shared
(admin) library gets no failure text, retry counts or upload references, and
no excluded entries.  Admins, and a student in their own library, see every
field.  Write-path responses (upload, review action, replacement) follow the
same rule.

Every regular account can read a shared admin library by default, so a plain
one cannot show a refusal.  For the refusal assertions ``secret-books`` is registered with the per-library ``visible_to_students``
flag OFF and the student has no explicit grant for it (404 by bare name, 403
with the ``admin:kb:`` prefix). ``shared-books`` keeps the default (visible)
and the student reads it purely by the default rule — no explicit grant —
still getting the trimmed view.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from deeptutor.access import account as user_context
from deeptutor.access import knowledge as knowledge_access
from deeptutor.api.routers import ocr_queue as queue_router
from deeptutor.api.routers import ocr_review as review_router
from deeptutor.core.errors import AccessError
from deeptutor.services.ocr_incremental.queue import QueuedFile
from deeptutor.services.ocr_incremental.visibility import OcrRecordView
from tests.account_fixtures import reset_scoped_user as reset_current_user
from tests.account_fixtures import set_scoped_user as set_current_user
from tests.multi_user.conftest import make_user as make_user
from tests.multi_user.conftest import mu_isolated_root as mu_isolated_root

SHARED = "shared-books"
SECRET = "secret-books"
OWN = "my-books"
STUDENT = "u_student"
OTHER_UPLOAD = {"kb": "KB-1", "file_id": "owui-file-of-bob", "filename": "bob_private.pdf"}
OWN_UPLOAD = {"kb": "KB-2", "file_id": "owui-file-of-student", "filename": "mine.pdf"}
REDACTED = ("error", "attempts", "upload_refs", "previous_errors")
PDF = b"%PDF-1.4\n%synthetic\n"


class FakeQueue:
    def __init__(self) -> None:
        self.rows: dict[str, QueuedFile] = {}
        self.enqueue_result: QueuedFile | None = None

    def add(self, *rows: QueuedFile) -> None:
        self.rows.update({row.file_id: row for row in rows})

    def list_files(self, key: str) -> list[QueuedFile]:
        return [row for row in self.rows.values() if row.kb_name == key]

    def status(self, file_id: str) -> QueuedFile:
        return self.rows[file_id]

    def enqueue(self, key: str, _target, **_kwargs) -> QueuedFile:
        assert self.enqueue_result is not None and self.enqueue_result.kb_name == key
        return self.enqueue_result


class FakeReviewStore:
    def __init__(self) -> None:
        self.keys: set[str] = {SHARED}

    def files(self, key: str, *, identity=None) -> list[dict]:
        if key not in self.keys:
            return []
        return [
            {
                "file_id": "f-gap",
                "name": "gap.pdf",
                "sha256": "c" * 64,
                "pages": [
                    {"page": 3, "state": "needs_review"},
                    {"page": 4, "state": "retry_failed", "error": "engine trace /srv/ocr/x"},
                ],
                "replacement_error": "excluded: /srv/staging/bob.pdf",
            }
        ]

    def entry(self, key: str, file_id: str, *, identity=None) -> dict | None:
        if key not in self.keys or file_id != "f-gap":
            return None
        return {"file_id": "f-gap", "name": "gap.pdf", "pages": {"3": {"state": "needs_review"}}}

    def act(self, key: str, file_id: str, page: int, action: str, *, identity=None) -> dict:
        return {"page": page, "state": "retry_queued", "error": "retry trace /srv/ocr/y"}


class TestOcrQueueVisibility:
    """A student with no explicit grant: default-visible ``SHARED`` reads trimmed,
    flag-off ``SECRET`` is refused, and they own ``OWN`` — against an admin."""

    @staticmethod
    def row(file_id: str, kb: str, state: str, **extra) -> QueuedFile:
        return QueuedFile(
            file_id=file_id,
            kb_name=kb,
            sha256=file_id[0] * 64,
            name=f"{file_id}.pdf",
            state=state,
            batch_id=None,
            enqueued_at=1.0,
            updated_at=2.0,
            **extra,
        )

    @staticmethod
    def get(client: TestClient, who: str, path: str):
        return client.get(path, headers={"x-test-user": who})

    @pytest.fixture(autouse=True)
    def knowledge_router_importable(self, tmp_path, monkeypatch):
        """The KB access check lives behind ``api.routers.knowledge``, which reads
        ``data/user/settings/main.yaml`` at import; a clean checkout has none."""
        from deeptutor.services.config import loader

        settings = tmp_path / "settings"
        settings.mkdir()
        (settings / "main.yaml").write_text("{}\n", encoding="utf-8")
        monkeypatch.setattr(loader, "get_runtime_settings_dir", lambda *_a: settings)
        return importlib.import_module("deeptutor.api.routers.knowledge")

    @pytest.fixture
    def users(self, mu_isolated_root, make_user):
        return {"admin": make_user("u_admin", role="admin"), "student": make_user(STUDENT)}

    @pytest.fixture
    def queue(self):
        return FakeQueue()

    @pytest.fixture
    def review_store(self):
        return FakeReviewStore()

    @pytest.fixture
    def own_key(self, users, knowledge_router_importable, queue, review_store):
        """The student's own library (``ocr_mode: modal_batch``) and its queue key."""
        token = set_current_user(users["student"])
        try:
            manager = knowledge_access.current_kb_manager()
            (manager.base_dir / OWN / "raw").mkdir(parents=True)
            manager.register_knowledge_base(OWN, description=OWN)
            manager.config["knowledge_bases"][OWN]["ocr_mode"] = "modal_batch"
            manager._save_config()
            scope = queue_router.resolve_queue_scope(OWN)
        finally:
            reset_current_user(token)
        assert not scope.shared
        queue.add(
            self.row(
                "o-failed",
                scope.key,
                "failed_or_manual",
                error="my own failure",
                upload_refs=[dict(OWN_UPLOAD)],
                attempts=2,
            ),
            self.row("o-excluded", scope.key, "excluded", error="duplicate of mine.pdf"),
        )
        review_store.keys.add(scope.key)
        return scope.key

    @pytest.fixture
    def client(
        self, users, own_key, queue, review_store, knowledge_router_importable, monkeypatch, tmp_path
    ):
        from deeptutor.services.ocr_incremental import service

        token = set_current_user(users["admin"])
        try:
            for name in (SHARED, SECRET):
                (knowledge_access.admin_kb_base_dir() / name / "raw").mkdir(parents=True)
                knowledge_access.admin_kb_manager().register_knowledge_base(name, description=name)
            # Hide secret-books from the default-read set; shared-books keeps
            # the default (visible). The student has no explicit grant for either.
            admin_manager = knowledge_access.admin_kb_manager()
            admin_manager.config["knowledge_bases"][SHARED]["visible_to_students"] = True
            admin_manager.config["knowledge_bases"][SECRET]["visible_to_students"] = False
            admin_manager._save_config()
        finally:
            reset_current_user(token)

        knowledge_access.invalidate_default_shared_libraries()

        queue.add(
            self.row(
                "a-failed",
                SHARED,
                "failed_or_manual",
                error="Traceback: /srv/data/admin/kbs/shared-books/raw/a.pdf",
                upload_refs=[dict(OTHER_UPLOAD)],
                attempts=3,
                previous_errors=[{"error": "boom /srv/x", "at": 1.0}],
            ),
            self.row("b-queued", SHARED, "queued", upload_refs=[dict(OTHER_UPLOAD)]),
            self.row("e-excluded", SHARED, "excluded", error="duplicate of bob_private.pdf"),
            self.row("s-secret", SECRET, "queued"),
        )
        monkeypatch.setattr(queue_router, "get_incremental_queue", lambda: queue)
        monkeypatch.setattr(review_router, "get_review_store", lambda: review_store)
        monkeypatch.setattr(service, "get_queue", lambda: queue)
        monkeypatch.setattr(service, "default_state_dir", lambda: tmp_path / "state")
        monkeypatch.setattr(service, "ensure_ticker", lambda: None)

        async def as_header_user(request: Request):
            token = set_current_user(users[request.headers["x-test-user"]])
            try:
                yield
            finally:
                reset_current_user(token)

        app = FastAPI(dependencies=[Depends(as_header_user)])

        @app.exception_handler(AccessError)
        async def _access_error(_request, exc: AccessError):
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

        app.include_router(queue_router.router, prefix="/api")
        app.include_router(review_router.router, prefix="/api")
        return TestClient(app)

    @pytest.fixture
    def shared_scope_for_own(self, monkeypatch):
        """Pretend the student's own library resolved as shared, to show a write route
        trims through ``OcrRecordView`` (a student cannot write a real shared library)."""
        real = review_router.resolve_queue_scope

        def resolve(kb_name: str, *, write: bool = False):
            return real(kb_name, write=write)._replace(shared=True)

        monkeypatch.setattr(review_router, "resolve_queue_scope", resolve)

    # --- shared library: read routes -------------------------------------------------

    def test_admin_sees_every_field_and_excluded_entries(self, client):
        listed = self.get(client, "admin", f"/api/knowledge-bases/{SHARED}/ocr-queue")
        assert listed.status_code == 200
        files = {f["file_id"]: f for f in listed.json()["files"]}
        assert set(files) == {"a-failed", "b-queued", "e-excluded"}
        failed = files["a-failed"]
        assert failed["error"].startswith("Traceback")
        assert failed["attempts"] == 3
        assert failed["upload_refs"] == [OTHER_UPLOAD]
        assert failed["previous_errors"]
        one = self.get(client, "admin", f"/api/knowledge-bases/{SHARED}/ocr-queue/e-excluded")
        assert one.status_code == 200 and one.json()["error"] == "duplicate of bob_private.pdf"

    def test_student_list_has_no_error_attempts_or_upload_refs(self, client):
        """Second case: a default-visible shared library (no explicit grant) is
        readable by the student, with the trimmed view."""
        listed = self.get(client, "student", f"/api/knowledge-bases/{SHARED}/ocr-queue")
        assert listed.status_code == 200
        files = {f["file_id"]: f for f in listed.json()["files"]}
        assert set(files) == {"a-failed", "b-queued"}
        for item in files.values():
            assert not set(REDACTED) & set(item)
            assert set(item) <= set(OcrRecordView.SHARED_QUEUE_FIELDS)
        assert files["a-failed"]["state"] == "failed_or_manual"
        for leaked in ("owui-file-of-bob", "bob_private", "/srv/", "Traceback"):
            assert leaked not in listed.text

    def test_student_single_entry_is_trimmed_and_excluded_is_hidden(self, client):
        one = self.get(client, "student", f"/api/knowledge-bases/{SHARED}/ocr-queue/a-failed")
        assert one.status_code == 200
        body = one.json()
        assert body["state"] == "failed_or_manual"
        assert not set(REDACTED) & set(body)
        hidden = self.get(client, "student", f"/api/knowledge-bases/{SHARED}/ocr-queue/e-excluded")
        assert hidden.status_code == 404
        assert "bob_private" not in hidden.text

    def test_student_review_list_has_no_error_text(self, client):
        student = self.get(client, "student", f"/api/knowledge-bases/{SHARED}/ocr-review")
        assert student.status_code == 200
        (entry,) = student.json()["files"]
        assert "replacement_error" not in entry
        assert [p.get("error") for p in entry["pages"]] == [None, None]
        assert [p["state"] for p in entry["pages"]] == ["needs_review", "retry_failed"]
        assert "/srv/" not in student.text
        admin = self.get(client, "admin", f"/api/knowledge-bases/{SHARED}/ocr-review")
        (full,) = admin.json()["files"]
        assert full["replacement_error"] and full["pages"][1]["error"]

    @pytest.mark.parametrize(
        ("kb_ref", "status"),
        [(SECRET, 404), (f"admin:kb:{SECRET}", 403), ("no-such-kb", 404)],
    )
    def test_student_unauthorised_library_is_refused_as_before(self, client, kb_ref, status):
        """``SECRET`` is a shared library flagged ``visible_to_students=False`` and
        not granted, so it is refused:
        404 by bare name, 403 with the ``admin:kb:`` prefix. An unknown name is 404."""
        for path in (
            f"/api/knowledge-bases/{kb_ref}/ocr-queue",
            f"/api/knowledge-bases/{kb_ref}/ocr-queue/s-secret",
            f"/api/knowledge-bases/{kb_ref}/ocr-review",
        ):
            refused = self.get(client, "student", path)
            assert refused.status_code == status, path
            assert "s-secret" not in refused.text

    # --- the student's own library ---------------------------------------------------

    def test_student_sees_everything_in_their_own_library(self, client):
        listed = self.get(client, "student", f"/api/knowledge-bases/{OWN}/ocr-queue")
        assert listed.status_code == 200
        files = {f["file_id"]: f for f in listed.json()["files"]}
        assert set(files) == {"o-failed", "o-excluded"}
        failed = files["o-failed"]
        assert failed["error"] == "my own failure"
        assert failed["attempts"] == 2
        assert failed["upload_refs"] == [OWN_UPLOAD]
        one = self.get(client, "student", f"/api/knowledge-bases/{OWN}/ocr-queue/o-excluded")
        assert one.status_code == 200 and one.json()["error"] == "duplicate of mine.pdf"
        review = self.get(client, "student", f"/api/knowledge-bases/{OWN}/ocr-review")
        (entry,) = review.json()["files"]
        assert entry["replacement_error"] and entry["pages"][1]["error"]

    def test_own_library_write_routes_return_full_records(self, client, queue, own_key):
        acted = client.post(
            f"/api/knowledge-bases/{OWN}/ocr-review/f-gap/pages/3",
            json={"action": "retry"},
            headers={"x-test-user": "student"},
        )
        assert acted.status_code == 200 and acted.json()["error"].startswith("retry trace")
        queue.enqueue_result = self.row(
            "r-new", own_key, "queued", error="old note", upload_refs=[dict(OWN_UPLOAD)]
        )
        replaced = client.post(
            f"/api/knowledge-bases/{OWN}/ocr-review/f-gap/replacement",
            files={"file": ("new.pdf", PDF, "application/pdf")},
            headers={"x-test-user": "student"},
        )
        assert replaced.status_code == 200, replaced.text
        assert replaced.json()["upload_refs"] == [OWN_UPLOAD]

    def test_write_routes_trim_through_the_view(self, client, queue, own_key, shared_scope_for_own):
        acted = client.post(
            f"/api/knowledge-bases/{OWN}/ocr-review/f-gap/pages/3",
            json={"action": "retry"},
            headers={"x-test-user": "student"},
        )
        assert acted.status_code == 200 and acted.json() == {"page": 3, "state": "retry_queued"}
        queue.enqueue_result = self.row(
            "r-new", own_key, "queued", error="old note", upload_refs=[dict(OTHER_UPLOAD)]
        )
        replaced = client.post(
            f"/api/knowledge-bases/{OWN}/ocr-review/f-gap/replacement",
            files={"file": ("new.pdf", PDF, "application/pdf")},
            headers={"x-test-user": "student"},
        )
        assert replaced.status_code == 200, replaced.text
        assert not set(REDACTED) & set(replaced.json())
        assert "owui-file-of-bob" not in replaced.text

    # --- upload response and fail-closed admin check ---------------------------------

    @pytest.mark.parametrize("shared", [False, True])
    def test_upload_response_follows_the_view(
        self, users, queue, knowledge_router_importable, monkeypatch, shared
    ):
        from deeptutor.services.ocr_incremental import intake, service

        kb_router = knowledge_router_importable
        rows = [
            self.row("u-new", "k", "queued", upload_refs=[dict(OTHER_UPLOAD)]),
            self.row("u-excl", "k", "excluded", error="duplicate of bob_private.pdf"),
        ]
        monkeypatch.setattr(intake, "accept_pdf_uploads", lambda *_a, **_k: rows)
        monkeypatch.setattr(service, "get_queue", lambda: queue)
        monkeypatch.setattr(service, "ensure_ticker", lambda: None)
        scope = queue_router.QueueScope("kb", "k", None, STUDENT, shared=shared)
        token = set_current_user(users["student"])
        try:
            out = asyncio.run(kb_router._commit_pdf_uploads(scope, []))
        finally:
            reset_current_user(token)
        assert [r["upload_status"] for r in out] == ["queued", "excluded"]
        if shared:
            assert all(not set(REDACTED) & set(r) for r in out)
        else:
            assert out[0]["upload_refs"] == [OTHER_UPLOAD] and out[1]["error"]

    @pytest.mark.parametrize(("shared", "redact"), [(True, True), (False, False)])
    def test_user_without_admin_flag_is_treated_as_non_admin(self, monkeypatch, shared, redact):
        monkeypatch.setattr(user_context, "get_current_user", lambda: SimpleNamespace(id="x"))
        view = OcrRecordView.for_scope(SimpleNamespace(shared=shared))
        assert view.redact is redact
        row = self.row("z-excl", "k", "excluded", error="secret text")
        assert view.shows(row) is not redact
        assert ("error" in view.queue_record(row)) is not redact
