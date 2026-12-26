# MIT-licensed project file (not derived from DeepTutor sources).
"""A library never reaches server files its account was not given."""

import asyncio
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import attachments, outputs, subagents
from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from deeptutor.services.auth import create_token
from tests._knowledge_router_import import import_knowledge_router

ROOTS = "DEEPTUTOR_LINKED_FOLDER_ROOTS"
SECRET = "victim's private notes"


@pytest.fixture
def lab(make_user, monkeypatch, tmp_path):
    knowledge = import_knowledge_router()
    users = {
        name: make_user(name, role="admin" if name == "operator" else "user")
        for name in ("victim", "mallory", "operator")
    }
    monkeypatch.delenv(ROOTS, raising=False)
    monkeypatch.setattr(knowledge, "_assert_provider_ready", lambda *_: None)
    tasks = []

    async def record(**kwargs):
        tasks.append(kwargs)

    async def noop(*args, **kwargs):
        pass

    real_task = knowledge.run_upload_processing_task
    monkeypatch.setattr(knowledge, "run_upload_processing_task", record)
    monkeypatch.setattr(
        "deeptutor.services.rag.factory.get_pipeline",
        lambda *a, **kw: SimpleNamespace(remove_document=noop),
    )
    app = FastAPI()
    signed_in = [Depends(require_auth)]
    app.include_router(knowledge.router, prefix="/api", dependencies=signed_in)
    app.include_router(subagents.router, prefix="/api/subagents", dependencies=signed_in)
    app.include_router(attachments.router, prefix="/files/attachments", dependencies=signed_in)
    app.include_router(outputs.router, prefix="/files/outputs")

    @app.exception_handler(AccessError)
    async def denied(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    client = TestClient(app)

    def call(user, method, path, *, base="/api/knowledge-bases", **kwargs):
        account = users[user]
        token = create_token(account.username, account.role, account.id)
        headers = {"Authorization": "Bearer " + token}
        return client.request(method, base + path, headers=headers, **kwargs)

    for user, name in (("victim", "private"), ("mallory", "mine"), ("operator", "shared")):
        created = call(user, "POST", "", data={"name": name, "rag_provider": "cheap_first"})
        assert created.status_code == 200, created.text
    tasks.clear()

    def store(user):
        root = users[user].scope.root
        return root / "knowledge_bases"

    for user in ("victim", "mallory", "operator"):
        catalog = store(user) / "kb_config.json"
        data = json.loads(catalog.read_text())
        for entry in data["knowledge_bases"].values():
            entry.update(status="ready", needs_reindex=False)
            entry.pop("progress", None)
        catalog.write_text(json.dumps(data))
    victim = store("victim") / "private"
    (victim / "raw").mkdir(parents=True, exist_ok=True)
    (victim / "raw" / "private.txt").write_text(SECRET)
    (victim / "notes.md").write_text(SECRET)

    def record_entry(user, name, **fields):
        """Write a catalog record the way an older release could have left it."""
        catalog = store(user) / "kb_config.json"
        data = json.loads(catalog.read_text())
        data["knowledge_bases"].setdefault(name, {"path": name}).update(fields)
        catalog.write_text(json.dumps(data))

    def entry(user, name):
        return json.loads((store(user) / "kb_config.json").read_text())["knowledge_bases"].get(name)

    yield SimpleNamespace(
        call=call,
        users=users,
        store=store,
        victim=victim,
        tasks=tasks,
        entry=entry,
        record=record_entry,
        tmp=tmp_path,
        knowledge=knowledge,
        real_task=real_task,
    )
    client.close()


def _spellings(lab):
    """Other ways to name the victim's folder, from inside an allowed root."""
    allowed = lab.tmp / "allowed"
    allowed.mkdir(exist_ok=True)
    link = allowed / "innocent"
    if not link.is_symlink():
        link.symlink_to(lab.victim, target_is_directory=True)
    return {
        "absolute": str(lab.victim),
        "dotdot": f"{allowed}/../data/users/victim/knowledge_bases/private",
        "symlink": str(link),
        "slash": f"{lab.victim}/",
        "sibling-prefix": str(lab.tmp / "allowed-not"),
        "case": str(allowed).replace("allowed", "ALLOWED"),
        "missing": str(lab.tmp / "no-such-folder"),
        "nul": "/tmp/\x00x",
        "home": "~no-such-account/x",
    }


def _open_routes(lab, path):
    yield "link", lab.call("mallory", "POST", "/mine/link-folder", json={"folder_path": path})
    yield (
        "obsidian",
        lab.call(
            "mallory", "POST", "/connect-obsidian", json={"name": "vault", "vault_path": path}
        ),
    )
    yield (
        "folder",
        lab.call(
            "mallory", "POST", "/connect-folder", json={"name": "linked", "folder_path": path}
        ),
    )
    yield "probe", lab.call("mallory", "POST", "/probe-folder", json={"folder_path": path})


@pytest.mark.parametrize("roots", [False, True])
def test_no_connect_route_accepts_a_folder_outside_the_roots(lab, monkeypatch, roots):
    spellings = _spellings(lab)
    (lab.tmp / "allowed-not").mkdir()
    if roots:
        monkeypatch.setenv(ROOTS, str(lab.tmp / "allowed"))
    refusals: dict[str, set] = {}
    for spelling, path in spellings.items():
        for route, response in _open_routes(lab, path):
            assert response.status_code == (400 if roots else 403), (spelling, route, response.text)
            assert str(lab.tmp) not in response.text
            refusals.setdefault(route, set()).add(response.text)
    # A folder that exists and one that does not get the same answer.
    assert all(len(answers) == 1 for answers in refusals.values()), refusals
    assert set(
        json.loads((lab.store("mallory") / "kb_config.json").read_text())["knowledge_bases"]
    ) == {"mine"}


def test_allowed_root_and_admin_links_still_work(lab, monkeypatch):
    allowed = lab.tmp / "allowed"
    (allowed / "course").mkdir(parents=True)
    (allowed / "course" / "a.txt").write_text("fine")
    (allowed / "course" / "leak.txt").symlink_to(lab.victim / "raw" / "private.txt")
    monkeypatch.setenv(ROOTS, str(allowed))
    linked = lab.call(
        "mallory", "POST", "/mine/link-folder", json={"folder_path": f"{allowed}/course/"}
    )
    assert linked.status_code == 200, linked.text
    synced = lab.call("mallory", "POST", f"/mine/sync-folder/{linked.json()['id']}")
    assert synced.status_code == 200, synced.text
    # The symlink inside the folder leaves the roots, so only the real file syncs.
    assert synced.json()["files"] == [str(allowed / "course" / "a.txt")]
    assert synced.json()["new_files"] == 1

    monkeypatch.delenv(ROOTS)
    anywhere = lab.tmp / "anywhere"
    anywhere.mkdir()
    (anywhere / "b.txt").write_text("admin")
    linked = lab.call(
        "operator", "POST", "/shared/link-folder", json={"folder_path": str(anywhere)}
    )
    assert linked.status_code == 200, linked.text
    synced = lab.call("operator", "POST", f"/shared/sync-folder/{linked.json()['id']}")
    assert synced.json()["new_files"] == 1
    for path, body in (
        ("/connect-obsidian", {"name": "vault", "vault_path": str(anywhere)}),
        ("/connect-marginnote4", {"name": "mn"}),
    ):
        response = lab.call("operator", "POST", path, json=body)
        assert response.status_code == 200, response.text
    missing = lab.call(
        "operator", "POST", "/connect-obsidian", json={"name": "v2", "vault_path": "/no/such"}
    )
    assert missing.status_code == 400 and "does not exist" in missing.text


def test_marginnote_without_a_path_still_connects(lab):
    response = lab.call("mallory", "POST", "/connect-marginnote4", json={"name": "mn"})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("actor", ["mallory", "operator"])
def test_marginnote_store_path_cannot_be_chosen(lab, actor):
    path = str(lab.tmp / "x.db")
    response = lab.call(actor, "POST", "/connect-marginnote4", json={"name": "mn", "db_path": path})
    assert response.status_code == 422, response.text
    assert lab.entry(actor, "mn") is None


@pytest.mark.parametrize("actor", ["mallory", "operator"])
def test_old_linked_folder_record_cannot_sync(lab, actor):
    metadata = lab.store("mallory") / "mine" / "metadata.json"
    data = json.loads(metadata.read_text()) if metadata.exists() else {}
    data["linked_folders"] = [
        {"id": "old", "path": str(lab.victim / "raw"), "added_at": "2026-01-01", "file_count": 1}
    ]
    metadata.write_text(json.dumps(data))
    ref = "/account:mallory:kb:mine"
    refused = lab.call(actor, "POST", f"{ref}/sync-folder/old")
    assert refused.status_code == 403, refused.text
    assert str(lab.victim) not in refused.text
    assert lab.tasks == []
    assert lab.call("mallory", "DELETE", f"{ref}/linked-folders/old").status_code == 200
    assert (lab.victim / "raw" / "private.txt").read_text() == SECRET


def test_link_replaced_by_a_symlink_is_refused_at_sync(lab, monkeypatch):
    allowed = lab.tmp / "allowed"
    (allowed / "course").mkdir(parents=True)
    monkeypatch.setenv(ROOTS, str(allowed))
    linked = lab.call(
        "mallory", "POST", "/mine/link-folder", json={"folder_path": str(allowed / "course")}
    )
    shutil.rmtree(allowed / "course")
    (allowed / "course").symlink_to(lab.victim / "raw", target_is_directory=True)
    refused = lab.call("mallory", "POST", f"/mine/sync-folder/{linked.json()['id']}")
    assert refused.status_code == 403, refused.text
    assert lab.tasks == []


def test_linked_files_are_checked_off_the_event_loop(lab, monkeypatch):
    from deeptutor.access.account import get_current_user
    from deeptutor.services.rag import linked_kb

    course = lab.tmp / "allowed" / "course"
    course.mkdir(parents=True)
    (course / "a.txt").write_text("fine")
    monkeypatch.setenv(ROOTS, str(course.parent))
    seen = []
    compare = linked_kb.reaches_other_account

    def record(folder, *args):
        try:
            asyncio.get_running_loop()
            seen.append("on the loop")
        except RuntimeError:
            seen.append(get_current_user().id)
        return compare(folder, *args)

    monkeypatch.setattr(linked_kb, "reaches_other_account", record)
    linked = lab.call("mallory", "POST", "/mine/link-folder", json={"folder_path": str(course)})
    synced = lab.call("mallory", "POST", f"/mine/sync-folder/{linked.json()['id']}")
    assert synced.json()["files"] == [str(course / "a.txt")]
    during_requests = len(seen)
    # The task calls itself by name once it has switched to the owner.
    monkeypatch.setattr(lab.knowledge, "run_upload_processing_task", lab.real_task)
    asyncio.run(lab.real_task(**lab.tasks[0]))
    assert during_requests >= 3 and len(seen) > during_requests
    assert set(seen) == {"mallory"}


def test_file_replaced_by_a_symlink_before_the_copy_is_skipped(lab, monkeypatch):
    allowed = lab.tmp / "allowed"
    (allowed / "course").mkdir(parents=True)
    source = allowed / "course" / "a.txt"
    source.write_text("fine")
    monkeypatch.setenv(ROOTS, str(allowed))
    linked = lab.call(
        "mallory", "POST", "/mine/link-folder", json={"folder_path": str(allowed / "course")}
    )
    lab.call("mallory", "POST", f"/mine/sync-folder/{linked.json()['id']}")
    source.unlink()
    source.symlink_to(lab.victim / "raw" / "private.txt")
    # The task calls itself by name once it has switched to the owner.
    monkeypatch.setattr(lab.knowledge, "run_upload_processing_task", lab.real_task)
    asyncio.run(lab.real_task(**lab.tasks[0]))
    assert list((lab.store("mallory") / "mine" / "raw").rglob("*.txt")) == []


@pytest.mark.parametrize(
    "field",
    ["external_path", "vault_path", "db_path", "type", "owner_id", "purpose", "path", "cwd"],
)
def test_config_refuses_every_field_outside_the_allowlist(lab, field):
    before = lab.entry("mallory", "mine")
    response = lab.call("mallory", "PUT", "/mine/config", json={field: str(lab.victim)})
    assert response.status_code == 400, response.text
    assert lab.entry("mallory", "mine") == before


def test_config_edits_only_a_library_the_caller_may_write(lab):
    edited = lab.call("mallory", "PUT", "/mine/config", json={"search_mode": "keyword"})
    assert edited.status_code == 200, edited.text
    assert lab.entry("mallory", "mine")["search_mode"] == "keyword"
    # Sending the whole GET payload back stays a no-op.
    current = lab.call("mallory", "GET", "/mine/config").json()["config"]
    assert lab.call("mallory", "PUT", "/mine/config", json=current).status_code == 200
    for ref in ("/account:victim:kb:private", "/admin:kb:shared", "/ghost"):
        denied = lab.call("mallory", "PUT", ref + "/config", json={"description": "x"})
        assert denied.status_code in {403, 404}, denied.text
    assert set(
        json.loads((lab.store("mallory") / "kb_config.json").read_text())["knowledge_bases"]
    ) == {"mine"}
    assert (
        lab.call("mallory", "PUT", "/mine/config", json={"description": {"a": 1}}).status_code
        == 400
    )


@pytest.mark.parametrize("field", ["external_path", "vault_path"])
def test_old_pointer_record_serves_nothing(lab, field):
    lab.record("mallory", "mine", **{field: str(lab.victim)})
    call = lab.call
    before = sorted(path for path in lab.victim.rglob("*"))
    responses = {
        "list": call("mallory", "GET", "/mine/files"),
        "download": call("mallory", "GET", "/mine/files/private.txt"),
        "preview": call("mallory", "GET", "/mine/file-preview-text/private.txt"),
        "page": call("mallory", "GET", "/mine/source-page?source_path=private.txt&page=1"),
        "upload": call(
            "mallory", "POST", "/mine/upload", files={"files": ("evil.txt", b"x", "text/plain")}
        ),
        "folder": call("mallory", "POST", "/mine/folders", json={"path": "evil"}),
        "move": call(
            "mallory",
            "POST",
            "/mine/files/move",
            json={"source": "private.txt", "dest_folder": "x"},
        ),
        "delete-file": call("mallory", "DELETE", "/mine/files/private.txt"),
    }
    assert {name: r.status_code for name, r in responses.items()} == dict.fromkeys(responses, 403)
    listed = next(row for row in call("mallory", "GET", "").json() if row["name"] == "mine")
    assert listed["status"] == "error"
    assert listed["statistics"]["raw_documents"] == 0
    details = call("mallory", "GET", "/mine").json()
    assert details["status"] == "error" and details["statistics"]["raw_documents"] == 0
    assert sorted(path for path in lab.victim.rglob("*")) == before

    assert call("mallory", "DELETE", "/mine").status_code == 200
    assert lab.entry("mallory", "mine") is None
    assert (lab.victim / "raw" / "private.txt").read_text() == SECRET


def test_old_records_reach_neither_retrieval_nor_the_vault_tools(lab):
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import (
        resolve_for_rag,
        resolve_kb_document_path,
        resolve_kb_manifest,
        resolve_kb_metadata,
    )
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    lab.record("mallory", "linked", type="linked", external_path=str(lab.victim))
    lab.record("mallory", "vault", type="obsidian", vault_path=str(lab.victim))
    lab.record("mallory", "mn", type="marginnote4", db_path=str(lab.victim / "x.db"))
    lab.record("mallory", "agent", type="subagent", agent_kind="codex", cwd=str(lab.victim))
    with account_context("mallory"):
        for name in ("linked", "vault", "mn", "agent"):
            metadata = resolve_kb_metadata(name)
            assert metadata["type"] and str(lab.victim) not in json.dumps(metadata)
        for name in ("linked", "vault"):
            resource = resolve_for_rag(name)
            with pytest.raises(AccessError) as denied:
                resolve_kb_dir(resource.base_dir, resource.name)
            assert denied.value.status_code == 403
            assert not resolve_kb_manifest(name).documents
            assert resolve_kb_document_path(name, "raw/private.txt") is None
    message = lab.call(
        "mallory",
        "POST",
        "/connections/agent/message",
        base="/api/subagents",
        json={"message": "ls"},
    )
    assert message.status_code == 403, message.text


def test_deleting_old_connected_records_keeps_the_external_files(lab):
    database = lab.victim / "x.db"
    database.write_bytes(b"victim database")
    lab.record("mallory", "linked", type="linked", external_path=str(lab.victim))
    lab.record("mallory", "vault", type="obsidian", vault_path=str(lab.victim))
    lab.record("mallory", "mn", type="marginnote4", db_path=str(database))
    before = sorted(path for path in lab.victim.rglob("*"))
    for name in ("linked", "vault", "mn"):
        response = lab.call("mallory", "DELETE", f"/{name}")
        assert response.status_code == 200, response.text
        assert lab.entry("mallory", name) is None
    assert sorted(path for path in lab.victim.rglob("*")) == before
    assert database.read_bytes() == b"victim database"


def test_students_still_read_an_admin_library_linked_outside_the_roots(lab):
    from deeptutor.access.account import account_context
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    lab.record("operator", "linked", type="linked", external_path=str(lab.tmp))
    with account_context("mallory"):
        assert resolve_kb_dir(lab.store("operator"), "linked") == Path(lab.tmp)


@pytest.mark.parametrize("name", ["page.html", "image.svg", "data.xml"])
def test_active_documents_are_served_without_the_app_origin(lab, name):
    raw = lab.store("mallory") / "mine" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / name).write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>")
    (raw / "paper.pdf").write_bytes(b"%PDF-1.4")
    active = lab.call("mallory", "GET", f"/mine/files/{name}")
    assert active.status_code == 200
    assert active.headers["x-content-type-options"] == "nosniff"
    assert active.headers["content-security-policy"].startswith("sandbox;")
    assert active.headers["content-disposition"].startswith("inline")
    pdf = lab.call("mallory", "GET", "/mine/files/paper.pdf")
    assert pdf.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in pdf.headers


def test_attachment_and_output_pages_are_sandboxed(lab, monkeypatch, tmp_path):
    page = tmp_path / "page.html"
    page.write_text("<script>1</script>")
    monkeypatch.setattr(
        attachments.LocalDiskAttachmentStore, "resolve_path", lambda *_a, **_k: page
    )
    monkeypatch.setattr(attachments, "attachments_open", lambda _owner: True)
    monkeypatch.setattr(outputs, "_resolve_output", lambda *_: page)
    attachment = lab.call("mallory", "GET", "/s/a/page.html", base="/files/attachments")
    assert attachment.status_code == 200, attachment.text
    assert attachment.headers["content-security-policy"].startswith("sandbox;")
    output = lab.call("mallory", "GET", "/page.html", base="/files/outputs")
    # Generated pages may be interactive; they run, but not as this origin.
    assert output.headers["content-security-policy"] == "sandbox allow-scripts"
    assert output.headers["x-content-type-options"] == "nosniff"


def test_workspace_refusal_does_not_reveal_whether_a_folder_exists(lab):
    from deeptutor.access.account import account_context
    from deeptutor.services.workspace import get_content_workspace_service

    with account_context("mallory"):
        service = get_content_workspace_service()
        errors = {
            service.validate(path)["error"] for path in (lab.victim, lab.tmp / "no-such-folder")
        }
    assert len(errors) == 1


def _agent_backend(monkeypatch):
    calls = []

    class Backend:
        kind = "codex"

        async def consult(self, message, *, cwd=None, **kwargs):
            calls.append(cwd)
            return SimpleNamespace(success=True, session_id="", final_text="done", error="")

    monkeypatch.setattr("deeptutor.services.subagent.get_backend", lambda kind: Backend())
    return calls


@pytest.mark.parametrize("cwd, runs", [("refused", False), ("", True), ("allowed", True)])
def test_a_refused_agent_folder_disables_the_whole_connection(lab, monkeypatch, cwd, runs):
    """An administrator's turn is the only one that reaches agents at all."""
    from deeptutor.access.account import account_context
    from deeptutor.capabilities.handoff.capability import HandoffCapability, HandoffError
    from deeptutor.capabilities.subagent.binding import connection_for_turn
    from deeptutor.core.context import UnifiedContext

    calls = _agent_backend(monkeypatch)
    allowed = lab.tmp / "allowed"
    allowed.mkdir()
    monkeypatch.setenv(ROOTS, str(allowed))
    folder = {"refused": str(lab.victim), "allowed": str(allowed), "": ""}[cwd]
    lab.record("mallory", "old", type="subagent", agent_kind="codex", cwd=folder)
    ref = "account:mallory:kb:old"

    class Stream:
        def __getattr__(self, name):
            async def ignore(*args, **kwargs):
                pass

            return ignore

    context = UnifiedContext(user_message="ls", knowledge_bases=[ref])
    with account_context("operator"):
        connection = connection_for_turn(context)
        handoff = HandoffCapability()._subagent(context, Stream(), ref)
        if runs:
            assert connection["cwd"] == folder
            asyncio.run(handoff)
        else:
            assert connection is None
            with pytest.raises(HandoffError) as refused:
                asyncio.run(handoff)
            assert str(lab.victim) not in str(refused.value)
    assert calls == ([folder or None] if runs else [])


def _server_folders(lab):
    data = lab.tmp / "data"
    folders = {
        "other-account": lab.victim / "raw",
        "users": data / "users",
        "system": data / "system" / "keys",
        "admin": lab.store("operator") / "shared",
        "data": data,
        "parent": lab.tmp,
    }
    for folder in folders.values():
        folder.mkdir(parents=True, exist_ok=True)
    return folders


@pytest.mark.parametrize("root", ["data", "parent", "/"])
def test_roots_that_cover_the_data_folder_open_nothing_in_it(lab, monkeypatch, root):
    folders = _server_folders(lab)
    course = lab.tmp / "course"
    course.mkdir()
    (course / "a.txt").write_text("fine")
    monkeypatch.setenv(ROOTS, str(folders.get(root, root)))
    metadata = lab.store("mallory") / "mine" / "metadata.json"
    for name, folder in folders.items():
        for route, response in _open_routes(lab, str(folder)):
            assert response.status_code == 400, (name, route, response.text)
            assert str(lab.tmp) not in response.text
        lab.record("mallory", "old", type="linked", external_path=str(folder))
        # A connected library lists no files, whatever it points to.
        assert lab.call("mallory", "GET", "/old/files").json() == {"files": []}
        from deeptutor.services.rag.kb_paths import resolve_kb_dir

        with pytest.raises(AccessError):
            resolve_kb_dir(lab.store("mallory"), "old")
        data = json.loads(metadata.read_text()) if metadata.exists() else {}
        data["linked_folders"] = [
            {"id": "old", "path": str(folder), "added_at": "2026-01-01", "file_count": 1}
        ]
        metadata.write_text(json.dumps(data))
        synced = lab.call("mallory", "POST", "/mine/sync-folder/old")
        assert synced.status_code == 403, (name, synced.text)
    assert lab.tasks == []

    if root != "data":
        linked = lab.call("mallory", "POST", "/mine/link-folder", json={"folder_path": str(course)})
        assert linked.status_code == 200, linked.text
    # The account's own library keeps working whatever the roots are.
    raw = lab.store("mallory") / "mine" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "own.txt").write_text("mine")
    assert lab.call("mallory", "GET", "/mine/files/own.txt").text == "mine"
    from deeptutor.services.rag.linked_kb import stored_path_allowed

    assert stored_path_allowed(lab.store("mallory"), raw)


@pytest.mark.parametrize("roots", [False, True])
def test_a_raw_folder_that_leaves_its_library_serves_nothing(lab, monkeypatch, roots):
    from deeptutor.access.account import account_context
    from deeptutor.services.kb_catalog.books import BookCatalog, CatalogRequest

    if roots:
        monkeypatch.setenv(ROOTS, "/")
    raw = lab.store("mallory") / "mine" / "raw"
    shutil.rmtree(raw, ignore_errors=True)
    raw.symlink_to(lab.victim / "raw", target_is_directory=True)
    (lab.victim / "raw" / "book.pdf").write_bytes(b"%PDF-1.4")
    before = sorted(lab.victim.rglob("*"))
    call = lab.call
    responses = {
        "list": call("mallory", "GET", "/mine/files"),
        "download": call("mallory", "GET", "/mine/files/private.txt"),
        "preview": call("mallory", "GET", "/mine/file-preview-text/private.txt"),
        "page": call("mallory", "GET", "/mine/source-page?source_path=private.txt&page=1"),
        "upload": call(
            "mallory", "POST", "/mine/upload", files={"files": ("evil.txt", b"x", "text/plain")}
        ),
        "folder": call("mallory", "POST", "/mine/folders", json={"path": "evil"}),
        "move": call(
            "mallory",
            "POST",
            "/mine/files/move",
            json={"source": "private.txt", "dest_folder": "x"},
        ),
        "delete": call("mallory", "DELETE", "/mine/files/private.txt"),
    }
    assert {name: r.status_code for name, r in responses.items()} == dict.fromkeys(responses, 403)
    assert call("mallory", "GET", "/mine").json()["statistics"]["raw_documents"] == 0
    with account_context("mallory"):
        catalog = BookCatalog(user_id="mallory", is_admin=False, request=CatalogRequest())
        library = next(row for row in catalog._libraries() if row.name == "mine")
        assert catalog.find(library.kb_id, "book.pdf") == (False, None)
        assert catalog.document_locations({"book.pdf"}) == {"book.pdf": []}
        assert not catalog._raw_document_exists(library, "book.pdf")
        assert catalog._raw_items(library, library.base_dir / "mine", {}, {}, [])[0] == []
    assert sorted(lab.victim.rglob("*")) == before
    # The library itself can still be removed, without following the link.
    assert call("mallory", "DELETE", "/mine").status_code == 200
    assert sorted(lab.victim.rglob("*")) == before


def test_admin_raw_folder_on_another_disk_still_reads_and_deletes(lab):
    raw = lab.store("operator") / "shared" / "raw"
    shutil.rmtree(raw, ignore_errors=True)
    disk = lab.tmp / "disk"
    disk.mkdir()
    (disk / "a.txt").write_text("big")
    raw.symlink_to(disk, target_is_directory=True)
    assert lab.call("operator", "GET", "/shared/files/a.txt").text == "big"
    deleted = lab.call("operator", "DELETE", "/shared/files/a.txt")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["path"] == "a.txt" and not (disk / "a.txt").exists()


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_a_raw_file_name_with_nul_is_refused(lab, method):
    (lab.store("mallory") / "mine" / "raw").mkdir(parents=True, exist_ok=True)
    assert lab.call("mallory", method, "/mine/files/a%00.txt").status_code == 403


def test_config_accepts_unchanged_fields_of_any_type(lab):
    lab.record("mallory", "mine", description=None, search_mode=None)
    current = lab.call("mallory", "GET", "/mine/config").json()["config"]
    assert current["description"] is None
    same = lab.call("mallory", "PUT", "/mine/config", json=current)
    assert same.status_code == 200, same.text
    edited = lab.call("mallory", "PUT", "/mine/config", json={**current, "search_mode": "keyword"})
    assert edited.status_code == 200, edited.text
    assert lab.entry("mallory", "mine")["search_mode"] == "keyword"
    assert lab.entry("mallory", "mine")["description"] is None
    changed = lab.call("mallory", "PUT", "/mine/config", json={"search_mode": None})
    assert changed.status_code == 400


@pytest.fixture
def workspace_call(lab):
    from deeptutor.api.routers.workspace import settings_router

    app = FastAPI()
    app.include_router(
        settings_router, prefix="/api/settings/workspace", dependencies=[Depends(require_auth)]
    )
    with TestClient(app, raise_server_exceptions=False) as client:

        def call(user, method, path, body):
            account = lab.users[user]
            token = create_token(account.username, account.role, account.id)
            return client.request(
                method,
                "/api/settings/workspace" + path,
                headers={"Authorization": "Bearer " + token},
                json=body,
            )

        yield call


def test_workspace_refusal_echoes_only_what_was_typed(lab, workspace_call):
    link = lab.tmp / "innocent"
    link.symlink_to(lab.victim, target_is_directory=True)
    answer = workspace_call("mallory", "POST", "/validate", {"path": f"{link}/"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["status"] == "invalid" and body["error"]
    assert body["path"] == f"{link}/" and body["display_name"] == "innocent"
    assert "victim" not in answer.text
    direct = workspace_call("mallory", "POST", "/validate", {"path": str(lab.victim)})
    # Nor may the identifier tell that both names lead to one folder.
    assert direct.json()["workspace_id"] != body["workspace_id"]
    own = lab.tmp / "own"
    own.mkdir()
    accepted = workspace_call("operator", "POST", "/validate", {"path": f"{own}/"}).json()
    assert accepted["status"] == "ready" and accepted["path"] == str(own)


@pytest.mark.parametrize("user", ["mallory", "operator"])
@pytest.mark.parametrize("path", ["/tmp/\x00x", "~no-such-account/x"])
@pytest.mark.parametrize("route", ["validate", "set", "create"])
def test_workspace_paths_that_name_no_folder_are_a_client_error(workspace_call, user, path, route):
    method, url, body = {
        "validate": ("POST", "/validate", {"path": path}),
        "set": ("PUT", "", {"path": path}),
        "create": ("POST", "/registrations", {"name": "x", "path": path}),
    }[route]
    answer = workspace_call(user, method, url, body)
    assert answer.status_code == 400, answer.text


@pytest.mark.parametrize("user, library", [("mallory", "mine"), ("operator", "shared")])
def test_reindex_skips_files_that_link_out_of_the_raw_folder(lab, monkeypatch, user, library):
    from deeptutor.access.account import account_context, get_current_user
    from deeptutor.services.rag.service import RAGService

    raw = lab.store(user) / library / "raw"
    shutil.rmtree(raw, ignore_errors=True)
    if user == "operator":
        # An administrator's folder may itself live on another disk.
        disk = lab.tmp / "disk"
        disk.mkdir()
        raw.symlink_to(disk, target_is_directory=True)
    else:
        raw.mkdir(parents=True)
    (raw / "own.txt").write_text("mine")
    (raw / "again.txt").symlink_to(raw / "own.txt")
    (raw / "leak.txt").symlink_to(lab.victim / "raw" / "private.txt")
    indexed = []

    async def initialize(self, *args, **kwargs):
        indexed.extend(Path(path).name for path in kwargs["file_paths"])
        return True

    monkeypatch.setattr(RAGService, "initialize", initialize)
    with account_context(user):
        asyncio.run(
            lab.knowledge.run_reindex_task(
                kb_name=library,
                base_dir=str(lab.store(user)),
                task_id="t",
                signature_hash="s",
                owner=get_current_user(),
            )
        )
    assert sorted(indexed) == ["again.txt", "own.txt"]
