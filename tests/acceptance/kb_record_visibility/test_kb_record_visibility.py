"""Knowledge-base records, progress, task logs and health for shared libraries.

Library access stays with ``multi_user.knowledge_access`` (a shared admin
library is readable, a flag-off one is refused).  A non-admin reading a shared
library gets no failure text, provider paths, server addresses, index storage
paths, task ids or parser device settings.  Admins see every field, and the
owner of a private library keeps their own diagnostics.  Task logs are bound to
the account that started them and to their library.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from contextlib import suppress
import importlib
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio

pytest.importorskip("fastapi")
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
import httpx

from deeptutor.access import knowledge as knowledge_access
from deeptutor.api.utils.task_id_manager import TaskIDManager
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.progress_tracker import ProgressStage, ProgressTracker
from deeptutor.services.kb_visibility import KbRecordView
from tests.account_fixtures import reset_scoped_user as reset_current_user
from tests.account_fixtures import set_scoped_user as set_current_user
from tests.casdoor_fake import save_grant
from tests.multi_user.conftest import make_user as make_user
from tests.multi_user.conftest import mu_isolated_root as mu_isolated_root
from tests.multi_user.conftest import seed_user as seed_user

SHARED = "shared-books"
LINKED = "linked-books"
OWN = "owner-books"
CREATED = "created-books"
LEAKS = (
    "/srv/secret",
    "/opt/secret",
    "Traceback",
    "secret.pdf",
    "127.0.0.1:9099",
    "cuda:7",
)
HIDDEN_METADATA = {
    "last_error",
    "last_error_at",
    "external_path",
    "vault_path",
    "db_path",
    "server_url",
}

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("library_search")]


class FakeParseService:
    def active_engine(self) -> str:
        return "mineru"


class FakeParser:
    def resolve_config(self):
        return SimpleNamespace(mode="cloud", device="cuda:7")

    def is_ready(self, _config):
        return SimpleNamespace(
            ready=False,
            reason="missing /opt/secret/parser",
            message="Install the parser from /opt/secret",
        )

    def supported_formats(self) -> set[str]:
        return {"pdf"}


class TestKbRecordVisibility:
    """An admin, a granted student, an ungranted student and a private owner."""

    @staticmethod
    async def get(client: httpx.AsyncClient, who: str, path: str, **kwargs):
        return await client.get(path, headers={"x-test-user": who}, **kwargs)

    @pytest.fixture
    def kb_router(self, tmp_path, monkeypatch):
        """The router reads ``data/user/settings/main.yaml`` at import; a clean
        checkout has none."""
        from deeptutor.services.config import loader

        settings = tmp_path / "settings"
        settings.mkdir()
        (settings / "main.yaml").write_text("{}\n", encoding="utf-8")
        monkeypatch.setattr(loader, "get_runtime_settings_dir", lambda *_a: settings)
        return importlib.import_module("deeptutor.api.routers.knowledge")

    @pytest.fixture
    def users(self, mu_isolated_root, make_user, seed_user):
        records = {
            "admin": seed_user("admin", role="admin"),
            "granted": seed_user("granted"),
            "plain": seed_user("plain"),
            "owner": seed_user("owner"),
        }
        return {
            name: make_user(record["id"], role=record["role"], username=name)
            for name, record in records.items()
        }

    @pytest.fixture
    def libraries(self, users, tmp_path):
        """One local shared library, one granted pointer library, one private one."""
        from tests._support.document_registry import register_documents
        from tests._support.libraries import create_library

        external = tmp_path / "external-index"
        external.mkdir()
        token = set_current_user(users["admin"])
        try:
            admin_manager = knowledge_access.admin_kb_manager()
            create_library(admin_manager, SHARED)
            admin_manager.config = admin_manager._load_config()
            shared_dir = admin_manager.base_dir / SHARED
            (shared_dir / "raw" / "book.pdf").write_bytes(b"%PDF-1.4\n")
            shared_id = register_documents(shared_dir / "metadata.json", ["book.pdf"])["book.pdf"]
            (shared_dir / "version-1").mkdir()
            (shared_dir / "version-1" / "meta.json").write_text(
                json.dumps({"signature": "sig", "embedding_model": "embed-secret"}),
                encoding="utf-8",
            )
            admin_manager.register_linked_kb(LINKED, str(external), "library_search")
            for name in (SHARED, LINKED):
                entry = admin_manager.config["knowledge_bases"][name]
                entry.update(
                    {
                        "rag_provider": "library_search",
                        "status": "error",
                        "last_error": "Traceback: /srv/secret/admin/secret.pdf",
                        "last_error_at": "2026-11-18T00:00:00",
                        "db_path": "/srv/secret/db.sqlite",
                        "server_url": "http://127.0.0.1:9099",
                    }
                )
            admin_manager.config["knowledge_bases"][LINKED]["vault_path"] = "/srv/secret/vault"
            admin_manager.config["knowledge_bases"][SHARED]["visible_to_students"] = True
            admin_manager._save_config()
            shared_tracker = ProgressTracker(SHARED, admin_manager.base_dir)
            shared_tracker.task_id = "visibility-shared-task"
            shared_tracker.update(
                ProgressStage.ERROR,
                message="Processing failed: /srv/secret/secret.pdf",
                file_name="secret.pdf",
                error="Traceback: /srv/secret/secret.pdf",
                message_key="Processing failed: {{error}}",
                message_params={"error": "/srv/secret/secret.pdf"},
            )
        finally:
            reset_current_user(token)
        knowledge_access.invalidate_default_shared_libraries()
        token = set_current_user(users["owner"])
        try:
            owner_manager = knowledge_access.current_kb_manager()
            create_library(owner_manager, OWN)
            owner_manager.config = owner_manager._load_config()
            entry = owner_manager.config["knowledge_bases"][OWN]
            entry["last_error"] = "Traceback: /srv/secret/owner/secret.pdf"
            # No embedding precheck on the upload/reindex routes under test.
            entry["rag_provider"] = "library_search"
            owner_manager._save_config()
            ProgressTracker(OWN, owner_manager.base_dir).update(
                ProgressStage.ERROR,
                message="Processing failed: /srv/secret/owner/secret.pdf",
                file_name="secret.pdf",
                error="Traceback: /srv/secret/owner/secret.pdf",
            )
        finally:
            reset_current_user(token)
        save_grant(
            users["granted"].id,
            {"knowledge_bases": [{"resource_id": f"admin:kb:{LINKED}"}]},
        )
        knowledge_access.invalidate_default_shared_libraries()
        return SimpleNamespace(external=external, shared_id=shared_id)

    @pytest_asyncio.fixture
    async def client(self, users, libraries, kb_router, monkeypatch):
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

        # ``require_admin`` short-circuits to the local admin when auth is off,
        # so the admin-gated routes are exercised with auth on and a real role.
        from deeptutor.api.routers import auth as auth_module
        from deeptutor.services.auth import TokenPayload

        async def as_token(request: Request):
            user = users[request.headers["x-test-user"]]
            return TokenPayload(
                username=user.username,
                role="admin" if user.is_admin else "user",
                user_id=str(user.id),
            )

        app.dependency_overrides[auth_module.require_auth] = as_token

        app.include_router(kb_router.router, prefix="/api")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            yield client

    @pytest_asyncio.fixture
    async def tasks(self, client, kb_router, monkeypatch):
        """Task ids minted by the real upload / create / reindex routes.

        Only the background workers are stubbed: the routes still resolve the
        library, mint the id and bind its scope, which is what the stream check
        depends on.  A wrong ``base_dir`` or a missing bind fails here.
        """

        async def worker(*_args, **_kwargs):
            return None

        for name in (
            "run_upload_processing_task",
            "run_initialization_task",
            "run_reindex_task",
        ):
            monkeypatch.setattr(kb_router, name, worker, raising=False)

        def upload(name: str):
            return [("files", (name, b"knowledge base note\n", "text/plain"))]

        shared = await client.post(
            f"/api/knowledge-bases/{SHARED}/upload",
            headers={"x-test-user": "admin"},
            files=upload("shared-note.txt"),
        )
        assert shared.status_code == 200, shared.text
        owned = await client.post(
            f"/api/knowledge-bases/{OWN}/upload",
            headers={"x-test-user": "owner"},
            files=upload("owner-note.txt"),
        )
        assert owned.status_code == 200, owned.text
        created = await client.post(
            "/api/knowledge-bases",
            headers={"x-test-user": "owner"},
            data={"name": CREATED, "rag_provider": "library_search"},
            files=upload("created-note.txt"),
        )
        assert created.status_code == 200, created.text
        reindexed = await client.post(
            f"/api/knowledge-bases/{OWN}/reindex",
            headers={"x-test-user": "owner"},
        )
        assert reindexed.status_code == 200, reindexed.text

        ids = SimpleNamespace(
            shared=shared.json()["task_id"],
            owner=owned.json()["task_id"],
            created=created.json()["task_id"],
            reindex=reindexed.json()["task_id"],
            unbound=TaskIDManager.get_instance().generate_task_id(
                "kb_upload", "visibility-unbound"
            ),
        )
        stream = kb_router.get_task_stream_manager()
        for task_id in (ids.shared, ids.owner, ids.created, ids.reindex, ids.unbound):
            stream.ensure_task(task_id)
            stream.emit_log(task_id, f"log for {task_id} /srv/secret/secret.pdf")
            stream.emit_complete(task_id)
        return ids

    @pytest.fixture
    def ws_app(self, kb_router, users, libraries, monkeypatch):
        """The WebSocket router with the same header-driven identity as HTTP."""
        from deeptutor.api.routers import auth as auth_module

        async def as_header_user(ws):
            return set_current_user(users[ws.headers.get("x-test-user", "plain")])

        monkeypatch.setattr(auth_module, "ws_require_auth", as_header_user)
        app = FastAPI()
        app.include_router(kb_router.ws_router, prefix="/ws")
        return app

    @staticmethod
    async def ws_frames(app, path: str, who: str, query: str = "") -> list[dict]:
        """Drive the ASGI WebSocket app directly: no portal thread, no TestClient."""
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": query.encode("utf-8"),
            "root_path": "",
            "headers": [(b"x-test-user", who.encode("utf-8"))],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
            "subprotocols": [],
            "state": {},
        }
        to_app: asyncio.Queue = asyncio.Queue()
        from_app: asyncio.Queue = asyncio.Queue()
        await to_app.put({"type": "websocket.connect"})

        async def receive():
            return await to_app.get()

        async def send(message):
            await from_app.put(message)

        running = asyncio.create_task(app(scope, receive, send))
        frames: list[dict] = []
        try:
            while True:
                # The polling loop idles at 1s; a terminal answer arrives at once.
                message = await asyncio.wait_for(from_app.get(), timeout=2.0)
                if message["type"] == "websocket.close":
                    break
                if message["type"] == "websocket.send":
                    frames.append(json.loads(message["text"]))
        except asyncio.TimeoutError:
            pass
        finally:
            await to_app.put({"type": "websocket.disconnect", "code": 1000})
            running.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await running
        return frames

    # --- one library record -----------------------------------------------------------

    async def test_admin_reads_every_library_field(self, client, users, library_search):
        from tests._support.library_seed import seed_library

        token = set_current_user(users["admin"])
        try:
            shared_dir = knowledge_access.admin_kb_manager().base_dir / SHARED
        finally:
            reset_current_user(token)
        await asyncio.to_thread(
            seed_library,
            shared_dir,
            library_search.fresh_label(),
            {"book.pdf": "Synthetic shared library text."},
        )
        shared = await self.get(client, "admin", f"/api/knowledge-bases/{SHARED}")
        assert shared.status_code == 200, shared.text
        body = shared.json()
        assert body["metadata"]["last_error"].startswith("Traceback")
        # Older records may hold a store path; nothing uses it, so nobody is shown it.
        assert "db_path" not in body["metadata"]
        assert body["metadata"]["server_url"] == "http://127.0.0.1:9099"
        assert body["progress"]["error"].startswith("Traceback")
        assert body["progress"]["task_id"]
        assert body["statistics"]["index_versions"]
        linked = await self.get(client, "admin", f"/api/knowledge-bases/{LINKED}")
        assert linked.status_code == 200, linked.text
        assert linked.json()["metadata"]["external_path"]
        assert linked.json()["metadata"]["vault_path"] == "/srv/secret/vault"

    async def test_student_record_has_no_admin_only_fields(self, client):
        for who in ("plain", "granted"):
            shared = await self.get(client, who, f"/api/knowledge-bases/{SHARED}")
            assert shared.status_code == 200, shared.text
            body = shared.json()
            assert not HIDDEN_METADATA & set(body["metadata"])
            assert body.get("path") is None
            assert "index_versions" not in body["statistics"]
            assert "error" not in body["statistics"]["progress"]
            assert body["progress"]["stage"] == "error"
            assert body["progress"]["message"] == KbRecordView.GENERIC_PROGRESS_ERROR
            for field in ("error", "file_name", "task_id", "message_key", "message_params"):
                assert field not in body["progress"]
            for leaked in LEAKS:
                assert leaked not in shared.text

    async def test_granted_student_pointer_record_hides_paths_and_server_url(self, client):
        linked = await self.get(client, "granted", f"/api/knowledge-bases/{LINKED}")
        assert linked.status_code == 200, linked.text
        metadata = linked.json()["metadata"]
        assert not HIDDEN_METADATA & set(metadata)
        assert linked.json().get("path") is None
        for leaked in LEAKS:
            assert leaked not in linked.text

    async def test_ungranted_student_cannot_open_a_granted_pointer_library(self, client):
        refused = await self.get(client, "plain", f"/api/knowledge-bases/{LINKED}")
        assert refused.status_code == 404
        assert "/srv/secret" not in refused.text

    async def test_private_owner_keeps_their_own_diagnostics(self, client):
        own = await self.get(client, "owner", f"/api/knowledge-bases/{OWN}")
        assert own.status_code == 200, own.text
        assert own.json()["metadata"]["last_error"].startswith("Traceback")
        progress = await self.get(client, "owner", f"/api/knowledge-bases/{OWN}/progress")
        assert progress.json()["error"].startswith("Traceback")
        assert progress.json()["file_name"] == "secret.pdf"

    # --- the list route ---------------------------------------------------------------

    async def test_list_route_trims_assigned_rows_only(self, client):
        admin = await self.get(client, "admin", "/api/knowledge-bases")
        assert admin.status_code == 200, admin.text
        admin_rows = {row["id"]: row for row in admin.json()}
        assert admin_rows[f"admin:kb:{SHARED}"]["metadata"]["last_error"]
        plain = await self.get(client, "plain", "/api/knowledge-bases")
        assert plain.status_code == 200, plain.text
        assigned = {row["id"]: row for row in plain.json()}[f"admin:kb:{SHARED}"]
        assert assigned["assigned"] is True
        assert not HIDDEN_METADATA & set(assigned["metadata"])
        assert "index_versions" not in assigned["statistics"]
        assert assigned["progress"]["stage"] == "error"
        assert "error" not in assigned["progress"]
        for leaked in LEAKS:
            assert leaked not in plain.text

    # --- progress and task logs ------------------------------------------------------

    async def test_progress_route_hides_error_file_and_task_id(self, client):
        admin = await self.get(client, "admin", f"/api/knowledge-bases/{SHARED}/progress")
        assert admin.status_code == 200
        assert admin.json()["error"] and admin.json()["file_name"] == "secret.pdf"
        assert admin.json()["task_id"]
        student = await self.get(client, "plain", f"/api/knowledge-bases/{SHARED}/progress")
        assert student.status_code == 200
        body = student.json()
        assert body["stage"] == "error"
        assert body["message"] == KbRecordView.GENERIC_PROGRESS_ERROR
        for field in ("error", "file_name", "task_id"):
            assert field not in body
        for leaked in LEAKS:
            assert leaked not in student.text

    async def test_indexing_run_hides_task_identity_and_failure_paths(self, client):
        run = {
            "schema": 1,
            "state": "failed",
            "task_id": "secret-task-id",
            "previous_task_id": "older-secret-task",
            "pid": 424242,
            "process_started_at": 1.0,
            "sources": ["/srv/secret/secret.pdf"],
            "error": "Traceback: /srv/secret/secret.pdf",
            "activity": "parsing /srv/secret/secret.pdf",
            "documents": {
                "secret.pdf": {
                    "status": "failed",
                    "reason": "cannot read /srv/secret/secret.pdf",
                    "detail": "SourcePageError: cannot read /srv/secret/secret.pdf",
                    "parse_reused": False,
                }
            },
        }
        journal = knowledge_access.admin_kb_base_dir() / SHARED / ".indexing-run.json"
        journal.write_text(json.dumps(run), encoding="utf-8")

        admin = await self.get(client, "admin", f"/api/knowledge-bases/{SHARED}/indexing-run")
        assert admin.status_code == 200, admin.text
        assert admin.json()["run"]["task_id"] == "secret-task-id"
        assert admin.json()["run"]["documents"]["secret.pdf"]["detail"].startswith(
            "SourcePageError"
        )

        student = await self.get(client, "plain", f"/api/knowledge-bases/{SHARED}/indexing-run")
        assert student.status_code == 200, student.text
        body = student.json()["run"]
        for field in ("task_id", "previous_task_id", "pid", "sources", "error", "activity"):
            assert field not in body
        assert "reason" not in body["documents"]["secret.pdf"]
        assert "detail" not in body["documents"]["secret.pdf"]
        assert body["documents"]["secret.pdf"]["status"] == "failed"
        # Document names stay: a granted reader can already list them through
        # ``/files``.  Paths, task identity and failure text must not survive.
        for leaked in ("/srv/secret", "Traceback", "127.0.0.1:9099", "cuda:7"):
            assert leaked not in student.text

    async def test_task_stream_open_to_admin_owner_and_nobody_else(self, client, tasks):
        admin = await self.get(client, "admin", f"/api/knowledge-bases/tasks/{tasks.shared}/stream")
        assert admin.status_code == 200
        assert tasks.shared in admin.text
        owner = await self.get(client, "owner", f"/api/knowledge-bases/tasks/{tasks.owner}/stream")
        assert owner.status_code == 200
        assert tasks.owner in owner.text
        for task_id in (tasks.shared, tasks.owner, tasks.created, tasks.reindex, tasks.unbound):
            refused = await self.get(
                client, "plain", f"/api/knowledge-bases/tasks/{task_id}/stream"
            )
            assert refused.status_code == 404, task_id
            assert "/srv/secret" not in refused.text

    async def test_route_bound_scopes_name_the_real_owner_and_library(self, tasks, users):
        """The routes must bind the account and the resolved library directory."""
        manager = TaskIDManager.get_instance()
        token = set_current_user(users["owner"])
        try:
            owner_base = knowledge_access.current_kb_base_dir()
        finally:
            reset_current_user(token)
        admin_base = knowledge_access.admin_kb_base_dir()
        expected = {
            tasks.shared: (users["admin"].id, f"admin:kb:{SHARED}", admin_base),
            tasks.owner: (users["owner"].id, f"user:kb:{OWN}", owner_base),
            tasks.created: (users["owner"].id, f"user:kb:{CREATED}", owner_base),
            tasks.reindex: (users["owner"].id, f"user:kb:{OWN}", owner_base),
        }
        for task_id, (owner_id, reference, base_dir) in expected.items():
            scope = (manager.get_task_metadata(task_id) or {}).get("knowledge_task_scope")
            assert scope, task_id
            assert scope["owner_id"] == str(owner_id)
            assert scope["kb_reference"] == reference
            assert scope["kb_dir"] == str((base_dir / reference.split(":kb:")[1]).resolve())
        assert (manager.get_task_metadata(tasks.unbound) or {}).get("knowledge_task_scope") is None

    async def test_owner_streams_their_own_create_and_reindex_tasks(self, client, tasks):
        for task_id in (tasks.created, tasks.reindex):
            mine = await self.get(client, "owner", f"/api/knowledge-bases/tasks/{task_id}/stream")
            assert mine.status_code == 200, mine.text
            other = await self.get(
                client, "granted", f"/api/knowledge-bases/tasks/{task_id}/stream"
            )
            assert other.status_code == 404

    # --- the progress WebSocket -------------------------------------------------------

    async def test_ws_progress_redacts_a_shared_library(self, ws_app):
        frames = await self.ws_frames(ws_app, f"/ws/knowledge-bases/{SHARED}/progress", "plain")
        assert frames, "expected one progress frame"
        data = frames[0]["data"]
        assert data["stage"] == "error"
        assert data["message"] == KbRecordView.GENERIC_PROGRESS_ERROR
        for field in ("error", "file_name", "task_id", "message_params"):
            assert field not in data
        for leaked in LEAKS:
            assert leaked not in json.dumps(frames)

    async def test_ws_progress_keeps_admin_diagnostics(self, ws_app):
        frames = await self.ws_frames(ws_app, f"/ws/knowledge-bases/{SHARED}/progress", "admin")
        assert frames, "expected one progress frame"
        assert frames[0]["data"]["error"].startswith("Traceback")
        assert frames[0]["data"]["file_name"] == "secret.pdf"

    async def test_ws_progress_refuses_an_unassigned_library(self, ws_app):
        frames = await self.ws_frames(ws_app, f"/ws/knowledge-bases/{LINKED}/progress", "plain")
        assert frames == [{"type": "error", "message": "Knowledge base not found"}]

    async def test_ws_progress_refuses_a_foreign_task_id(self, ws_app, tasks):
        """A reader cannot aim their own library's socket at someone else's task."""
        frames = await self.ws_frames(
            ws_app,
            f"/ws/knowledge-bases/{OWN}/progress",
            "owner",
            query=f"task_id={tasks.shared}",
        )
        assert frames == [{"type": "error", "message": "Task not found"}]

    async def test_ws_progress_accepts_the_owners_own_task_id(self, ws_app, tasks):
        TaskIDManager.get_instance().update_task_status(
            tasks.owner, "error", error="Traceback: /srv/secret/owner/secret.pdf"
        )
        frames = await self.ws_frames(
            ws_app,
            f"/ws/knowledge-bases/{OWN}/progress",
            "owner",
            query=f"task_id={tasks.owner}",
        )
        assert frames, "expected the owner's own progress"
        assert frames[0]["type"] == "progress"
        data = frames[0]["data"]
        assert data["task_id"] == tasks.owner
        assert data["stage"] == "error"
        # A private library's own failure text stays readable to its owner.
        assert data["error"].startswith("Traceback")

    async def test_ws_bare_name_stays_inside_the_callers_account(self, ws_app, users):
        """A private library named like a shared one must not cross-talk."""
        from tests._support.libraries import create_library

        token = set_current_user(users["owner"])
        try:
            manager = knowledge_access.current_kb_manager()
            create_library(manager, SHARED)
        finally:
            reset_current_user(token)
        frames = await self.ws_frames(ws_app, f"/ws/knowledge-bases/{SHARED}/progress", "owner")
        assert frames, "expected the owner's own empty library state"
        assert frames[0]["data"]["message"] == "Knowledge base created (no documents yet)."
        for leaked in LEAKS:
            assert leaked not in json.dumps(frames)

    # --- health, readiness and internal errors ---------------------------------------

    async def test_health_is_counts_only_for_non_admins(self, client, kb_router, monkeypatch):
        full = await self.get(client, "admin", "/api/knowledge-bases/health")
        assert full.status_code == 200
        assert "config_file" in full.json() and "base_dir" in full.json()
        summary = await self.get(client, "plain", "/api/knowledge-bases/health")
        assert summary.status_code == 200
        assert set(summary.json()) == {"status", "knowledge_bases_count"}
        monkeypatch.setattr(
            kb_router,
            "_knowledge_health",
            lambda: {
                "status": "error",
                "error": "cannot read /srv/secret",
                "traceback": "Traceback: /srv/secret",
                "knowledge_bases_count": 0,
            },
        )
        failed = await self.get(client, "plain", "/api/knowledge-bases/health")
        assert failed.status_code == 200
        assert set(failed.json()) == {"status", "knowledge_bases_count"}
        assert "/srv/secret" not in failed.text
        admin_failed = await self.get(client, "admin", "/api/knowledge-bases/health")
        assert admin_failed.json()["traceback"].startswith("Traceback")

    async def test_readiness_hides_parser_message_and_device(self, client, monkeypatch):
        from deeptutor.services import parsing
        from deeptutor.services.embedding import config as embedding_config
        from deeptutor.services.parsing.engines import factory

        monkeypatch.setattr(parsing, "get_parse_service", lambda: FakeParseService())
        # Replacing ``get_parser`` itself would outlive this test in every module that is
        # first imported while it is replaced.
        monkeypatch.setitem(factory._ENGINE_LOADERS, "mineru", lambda: FakeParser)
        monkeypatch.setattr(
            embedding_config,
            "get_embedding_config",
            lambda: SimpleNamespace(model="embed-model"),
        )
        admin = await self.get(client, "admin", f"/api/knowledge-bases/{SHARED}/indexing-readiness")
        assert admin.status_code == 200, admin.text
        assert admin.json()["message"] and admin.json()["device"] == "cuda:7"
        student = await self.get(
            client, "plain", f"/api/knowledge-bases/{SHARED}/indexing-readiness"
        )
        assert student.status_code == 200, student.text
        body = student.json()
        for field in ("reason", "message", "mode", "device"):
            assert field not in body
        assert body["ready"] is False and body["parser"] == "mineru"
        for leaked in LEAKS:
            assert leaked not in student.text

    async def test_source_page_errors_do_not_echo_paths(self, client, monkeypatch, libraries):
        from deeptutor.services.rag import source_visuals

        def explode(*_args, **_kwargs):
            raise OSError("cannot open /srv/secret/secret.pdf")

        monkeypatch.setattr(source_visuals, "page_image", explode)
        for who in ("admin", "plain"):
            failed = await self.get(
                client,
                who,
                f"/api/knowledge-bases/{SHARED}/source-page",
                params={"document_id": libraries.shared_id, "page": 1},
            )
            assert failed.status_code == 422, failed.text
            assert "/srv/secret" not in failed.text

    async def test_book_catalog_uses_the_same_library_gate_as_source_page(self, client):
        for who, library, expected in (
            ("plain", LINKED, 404),
            ("plain", OWN, 404),
            ("granted", LINKED, 409),
        ):
            catalog = await self.get(
                client,
                who,
                f"/api/knowledge-bases/{library}/book-catalog",
                params={"document_key": "book.pdf"},
            )
            source = await self.get(
                client,
                who,
                f"/api/knowledge-bases/{library}/source-page",
                params={"document_id": "unreadable-document", "page": 1},
            )
            assert catalog.status_code == expected == source.status_code, catalog.text
            assert "/srv/secret" not in catalog.text

    async def test_book_catalog_build_errors_are_generic(self, client, monkeypatch):
        from deeptutor.services.rag.pipelines.library_search.book_catalog import (
            TreeCatalogBuilder,
        )

        def explode(_cls, _resource, _document_key):
            raise OSError("cannot read /srv/secret/tree_catalog.json")

        monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(explode))
        for who in ("admin", "plain", "granted"):
            failed = await self.get(
                client,
                who,
                f"/api/knowledge-bases/{SHARED}/book-catalog",
                params={"document_key": "book.pdf"},
            )
            assert failed.status_code == 422, failed.text
            assert failed.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
            assert "/srv/secret" not in failed.text

    async def test_book_catalog_reads_a_shared_library_for_learners(self, client, monkeypatch):
        """A reader with library access gets the catalog under the same gate as source-page."""
        from deeptutor.services.rag.pipelines.library_search.book_catalog import (
            DocumentSectionCatalog,
            TreeCatalogBuilder,
            TreeDocument,
            TreeSection,
        )

        document = TreeDocument(
            document_key="book.pdf",
            source_digest="b" * 64,
            file_name="book.pdf",
            min_page=0,
            max_page=1,
            sections=(TreeSection("Chapter 1", 0, 1, "page", 1),),
            parse_state={"file": "ovisocr@3.json", "size": 1, "mtime_ns": 1},
        )

        def sections(cls, _resource, document_key):
            assert document_key == "book.pdf"
            return DocumentSectionCatalog(
                document,
                (
                    {
                        "title": "Chapter 1",
                        "start_page": 0,
                        "end_page": 1,
                        "locator_kind": "page",
                        "level": 1,
                    },
                ),
                False,
            )

        def page_count(cls, resource, document_key, source_digest):
            assert resource.name == SHARED
            assert document_key == "book.pdf"
            assert source_digest == document.source_digest
            return 2

        monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(sections))
        monkeypatch.setattr(TreeCatalogBuilder, "document_page_count", classmethod(page_count))
        for who in ("admin", "plain"):
            catalog = await self.get(
                client,
                who,
                f"/api/knowledge-bases/{SHARED}/book-catalog",
                params={"document_key": "book.pdf"},
            )
            assert catalog.status_code == 200, catalog.text
            body = catalog.json()
            assert body["kb_name"] == SHARED
            assert body["page_count"] == 2
            assert body["sections"] == [
                {"title": "Chapter 1", "level": 1, "start_page": 1, "end_page": 2}
            ]
            assert catalog.headers["cache-control"] == "private, no-store"
            assert catalog.headers["x-content-type-options"] == "nosniff"
            for leaked in LEAKS:
                assert leaked not in catalog.text

    async def test_detail_internal_errors_are_generic(self, client, kb_router, monkeypatch):
        def explode(_resource):
            raise OSError("cannot stat /srv/secret/kb")

        monkeypatch.setattr(kb_router, "manager_for_resource", explode)
        for who in ("admin", "plain"):
            failed = await self.get(client, who, f"/api/knowledge-bases/{SHARED}")
            assert failed.status_code == 500, failed.text
            assert failed.json()["detail"] == kb_router._INTERNAL_ERROR
            assert "/srv/secret" not in failed.text

    async def test_text_preview_error_is_generic_for_shared_readers(
        self, client, kb_router, monkeypatch, libraries
    ):
        from deeptutor.utils.document_extractor import DocumentExtractionError

        async def explode(*_args, **_kwargs):
            raise DocumentExtractionError("cannot parse /srv/secret/secret.pdf")

        monkeypatch.setattr(kb_router, "extract_text_from_path_isolated", explode)
        student = await self.get(
            client,
            "plain",
            f"/api/knowledge-bases/{SHARED}/documents/{libraries.shared_id}/preview-text",
        )
        assert student.status_code == 422, student.text
        assert student.json()["detail"] == KbRecordView.GENERIC_PREVIEW_ERROR
        assert "/srv/secret" not in student.text
        admin = await self.get(
            client,
            "admin",
            f"/api/knowledge-bases/{SHARED}/documents/{libraries.shared_id}/preview-text",
        )
        assert admin.status_code == 422
        assert "/srv/secret/secret.pdf" in admin.json()["detail"]

    # --- translated progress lines ------------------------------------------------------

    async def test_safe_translation_keys_survive_for_learners(self, client):
        tracker = ProgressTracker(SHARED, knowledge_access.admin_kb_base_dir())
        tracker.update(
            ProgressStage.PROCESSING_DOCUMENTS,
            message_key="Indexing {{name}}",
            message_params={"name": "chapter1/book.pdf"},
            current=1,
            total=2,
        )
        student = await self.get(client, "plain", f"/api/knowledge-bases/{SHARED}/progress")
        assert student.status_code == 200, student.text
        body = student.json()
        assert body["message_key"] == "Indexing {{name}}"
        assert body["message_params"] == {"name": "chapter1/book.pdf"}
        assert body["message"] == "Indexing chapter1/book.pdf"

    async def test_path_bearing_translation_params_are_dropped(self, client):
        tracker = ProgressTracker(SHARED, knowledge_access.admin_kb_base_dir())
        tracker.update(
            ProgressStage.PROCESSING_DOCUMENTS,
            message_key="Indexing {{name}}",
            message_params={"name": "/srv/secret/secret.pdf"},
            current=1,
            total=2,
        )
        student = await self.get(client, "plain", f"/api/knowledge-bases/{SHARED}/progress")
        assert student.status_code == 200, student.text
        body = student.json()
        assert "message_key" not in body and "message_params" not in body
        assert body["message"] == KbRecordView.GENERIC_PROGRESS_MESSAGE
        for leaked in LEAKS:
            assert leaked not in student.text

    # --- linked folders and local-folder linking ---------------------------------------

    async def test_linked_folder_paths_are_admin_only(self, client, users, tmp_path):
        papers = tmp_path / "papers"
        papers.mkdir()
        (papers / "note.txt").write_text("paper note\n", encoding="utf-8")
        token = set_current_user(users["admin"])
        try:
            knowledge_access.admin_kb_manager().link_folder(SHARED, str(papers))
        finally:
            reset_current_user(token)

        admin = await self.get(client, "admin", f"/api/knowledge-bases/{SHARED}/linked-folders")
        assert admin.status_code == 200, admin.text
        assert admin.json()[0]["path"] == str(papers.resolve())

        student = await self.get(client, "plain", f"/api/knowledge-bases/{SHARED}/linked-folders")
        assert student.status_code == 200, student.text
        row = student.json()[0]
        assert row["path"] == "papers"
        assert row["file_count"] == 1
        assert str(tmp_path) not in student.text

    async def test_connect_folder_is_refused_without_configured_roots(self, client, monkeypatch):
        from deeptutor.services.rag import linked_kb

        monkeypatch.delenv(linked_kb.LINK_ROOTS_ENV, raising=False)
        probe = await client.post(
            "/api/knowledge-bases/probe-folder",
            headers={"x-test-user": "plain"},
            json={"folder_path": "/srv/secret", "rag_provider": "library_search"},
        )
        assert probe.status_code == 403, probe.text
        assert "/srv/secret" not in probe.text
        connect = await client.post(
            "/api/knowledge-bases/connect-folder",
            headers={"x-test-user": "plain"},
            json={"name": "stolen", "folder_path": "/srv/secret", "rag_provider": "library_search"},
        )
        assert connect.status_code == 403, connect.text
        assert "/srv/secret" not in connect.text

    async def test_probe_inside_the_roots_hides_path_and_failure_text(
        self, client, tmp_path, monkeypatch
    ):
        from deeptutor.services.rag import linked_kb

        root = tmp_path / "link-root"
        folder = root / "index"
        folder.mkdir(parents=True)
        monkeypatch.setenv(linked_kb.LINK_ROOTS_ENV, str(root))
        probe = await client.post(
            "/api/knowledge-bases/probe-folder",
            headers={"x-test-user": "plain"},
            json={"folder_path": str(folder), "rag_provider": "library_search"},
        )
        assert probe.status_code == 200, probe.text
        body = probe.json()
        assert body["external_path"] == ""
        assert body["ok"] is False
        assert str(folder) not in probe.text
        connect = await client.post(
            "/api/knowledge-bases/connect-folder",
            headers={"x-test-user": "plain"},
            json={"name": "my-link", "folder_path": str(folder), "rag_provider": "library_search"},
        )
        assert connect.status_code == 400, connect.text
        assert connect.json()["detail"] == KbRecordView.GENERIC_LINK_ERROR
        assert str(folder) not in connect.text

    async def test_admin_probe_keeps_the_resolved_path(self, client, tmp_path, monkeypatch):
        from deeptutor.services.rag import linked_kb

        folder = tmp_path / "admin-index"
        folder.mkdir()
        monkeypatch.delenv(linked_kb.LINK_ROOTS_ENV, raising=False)
        probe = await client.post(
            "/api/knowledge-bases/probe-folder",
            headers={"x-test-user": "admin"},
            json={"folder_path": str(folder), "rag_provider": "library_search"},
        )
        assert probe.status_code == 200, probe.text
        assert probe.json()["external_path"] == str(folder.resolve())

    async def test_lightrag_server_config_and_preflight_are_admin_only(self, client):
        for path in (
            "/api/knowledge-bases/rag-pipelines/lightrag-server/config",
            "/api/knowledge-bases/rag-pipelines/lightrag_server/preflight",
        ):
            refused = await self.get(client, "plain", path)
            assert refused.status_code == 403, f"{path}: {refused.text}"
        refused = await client.put(
            "/api/knowledge-bases/rag-pipelines/lightrag-server/config",
            headers={"x-test-user": "plain"},
            json={"server_url": "http://127.0.0.1:9099"},
        )
        assert refused.status_code == 403, refused.text

    # --- fail closed ------------------------------------------------------------------

    async def test_missing_admin_flag_is_a_non_admin(self, monkeypatch):
        from deeptutor.access import account as user_context

        monkeypatch.setattr(user_context, "get_current_user", lambda: SimpleNamespace(id="x"))
        assert KbRecordView.for_resource(SimpleNamespace(source="admin")).redact is True
        assert KbRecordView.for_resource(SimpleNamespace(source="user")).redact is False
