"""Per-library student visibility: the admin 「对学生可见」 switch.

``visible_to_students`` lives on the admin ``kb_config.json`` entry (missing =
visible). Switching it off trims the shared-by-default read set everywhere
(catalogue, listings, ``resolve_kb``), while explicit per-user grants stay
additive and admins keep full access. The toggle endpoint is admin-only.
"""

# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
import httpx
import pytest

pytestmark = pytest.mark.usefixtures("explicit_admin")

from deeptutor.api.routers import kb_catalog
from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.multi_user.knowledge_access import (
    admin_kb_base_dir,
    admin_kb_manager,
    list_visible_knowledge_bases,
    resolve_kb,
)
from deeptutor.multi_user.models import CurrentUser
from deeptutor.services.auth import TokenPayload
from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService
from deeptutor.services.kb_catalog.books import DocMetaStore, OcrPageCounts
from deeptutor.services.ocr_incremental import service as ocr_service
from tests._knowledge_router_import import import_knowledge_router
from tests._support.libraries import create_library
from tests._support.library_seed import seed_library
from tests.casdoor_fake import save_grant

kb_router = import_knowledge_router()


class UserInstaller:
    """Install the request user in the event loop and mint its token payload.

    The payload feeds the real ``require_admin`` (via a ``require_auth``
    override), so the admin gate itself is exercised, not stubbed out.
    """

    def __init__(self) -> None:
        self.user: CurrentUser | None = None

    async def __call__(self):
        assert self.user is not None
        token = set_current_user(self.user)
        try:
            yield self.user
        finally:
            reset_current_user(token)

    async def payload(self) -> TokenPayload:
        assert self.user is not None
        return TokenPayload(username=self.user.username, role=self.user.role, user_id=self.user.id)


def make_kb(root: Path, name: str, service) -> Path:
    """Create and seed a library that the visibility tests can publish."""
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    manager = KnowledgeBaseManager(base_dir=root)
    create_library(manager, name)
    kb = root / name
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    seed_library(kb, service.fresh_label(), {"book.pdf": "%PDF-1.4 xyz1"})
    return kb


def set_flag(name: str, value: bool) -> None:
    service = KnowledgeBaseConfigService.get_instance(admin_kb_base_dir() / "kb_config.json")
    service.set_kb_config(name, {"visible_to_students": value})


@pytest.fixture
def env(mu_isolated_root, make_user, seed_user, monkeypatch, reset_ocr_service, library_search):
    import deeptutor.api.routers.auth as auth_router
    from deeptutor.multi_user import paths as mu_paths

    reset_ocr_service()

    accounts = {"admin": seed_user("admin", role="admin")}
    accounts["alice"] = seed_user("alice")
    alice = make_user(accounts["alice"]["id"], username="alice")
    admin = make_user(accounts["admin"]["id"], username="admin", role="admin")

    admin_root = Path(mu_paths.ADMIN_WORKSPACE_ROOT) / "knowledge_bases"
    make_kb(admin_root, "shared-open", library_search)
    make_kb(admin_root, "shared-hidden", library_search)
    manager = admin_kb_manager()
    for name in ("shared-open", "shared-hidden"):
        manager.config["knowledge_bases"][name]["visible_to_students"] = True
    manager._save_config()
    set_flag("shared-hidden", False)

    installer = UserInstaller()
    app = FastAPI()
    app.include_router(
        kb_catalog.router, prefix="/api/kb-catalog", dependencies=[Depends(installer)]
    )
    app.include_router(kb_router.router, prefix="/api", dependencies=[Depends(installer)])
    # require_admin stays real; only token decoding is replaced by the payload
    # of the user the installer already put on the contextvar.
    app.dependency_overrides[require_auth] = installer.payload

    @app.exception_handler(AccessError)
    async def access_error(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    # This sandbox cannot wake an event loop from another thread; run the
    # catalogue's off-loop hop synchronously here (production keeps to_thread).
    async def run_sync(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(kb_catalog, "asyncio", SimpleNamespace(to_thread=run_sync))

    yield SimpleNamespace(
        app=app,
        installer=installer,
        alice=alice,
        admin=admin,
        alice_id=accounts["alice"]["id"],
    )
    reset_ocr_service()


async def request(env, user, method: str, path: str, **kwargs):
    env.installer.user = user
    transport = httpx.ASGITransport(app=env.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.asyncio
async def test_missing_flag_keeps_library_visible(env) -> None:
    response = await request(env, env.alice, "GET", "/api/kb-catalog/books")
    assert response.status_code == 200
    ids = {row["kb_id"] for row in response.json()["libraries"]}
    assert "admin:kb:shared-open" in ids


@pytest.mark.asyncio
async def test_flag_off_hides_library_from_empty_grant_user(env, as_user) -> None:
    response = await request(env, env.alice, "GET", "/api/kb-catalog/books")
    assert response.status_code == 200
    body = response.json()
    ids = {row["kb_id"] for row in body["libraries"]}
    assert "admin:kb:shared-hidden" not in ids
    assert all(item["kb_id"] != "admin:kb:shared-hidden" for item in body["items"])

    filtered = await request(
        env, env.alice, "GET", "/api/kb-catalog/books", params={"kb": "admin:kb:shared-hidden"}
    )
    assert filtered.status_code == 404

    with as_user(env.alice_id, username="alice"):
        listed = {row["id"] for row in list_visible_knowledge_bases()}
        assert "admin:kb:shared-hidden" not in listed
        # A qualified admin ref keeps the upstream "not assigned" 403; a bare
        # name is simply not found (404). Either way the library is unreadable.
        with pytest.raises(AccessError) as qualified:
            resolve_kb("admin:kb:shared-hidden")
        assert qualified.value.status_code == 403
        with pytest.raises(AccessError) as bare:
            resolve_kb("shared-hidden")
        assert bare.value.status_code == 404


@pytest.mark.asyncio
async def test_explicit_grant_still_reaches_a_hidden_library(env, as_user) -> None:
    save_grant(
        env.alice_id,
        {"knowledge_bases": [{"resource_id": "admin:kb:shared-hidden"}]},
    )
    with as_user(env.alice_id, username="alice"):
        listed = {row["id"] for row in list_visible_knowledge_bases()}
        assert "admin:kb:shared-hidden" in listed
        resource = resolve_kb("admin:kb:shared-hidden")
        assert resource.read_only is True

    response = await request(
        env, env.alice, "GET", "/api/kb-catalog/books", params={"kb": "admin:kb:shared-hidden"}
    )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_admin_still_sees_a_hidden_library(env) -> None:
    response = await request(env, env.admin, "GET", "/api/kb-catalog/books")
    assert response.status_code == 200
    ids = {row["kb_id"] for row in response.json()["libraries"]}
    assert {"admin:kb:shared-open", "admin:kb:shared-hidden"} <= ids


@pytest.mark.asyncio
async def test_ranged_raw_file_read_keeps_library_visibility(env) -> None:
    """Range requests must not slip past the library access check."""
    open_files = (
        await request(env, env.admin, "GET", "/api/knowledge-bases/shared-open/files")
    ).json()["files"]
    open_id = next(row["document_id"] for row in open_files if row["name"] == "book.pdf")
    hidden_files = (
        await request(env, env.admin, "GET", "/api/knowledge-bases/shared-hidden/files")
    ).json()["files"]
    hidden_id = next(row["document_id"] for row in hidden_files if row["name"] == "book.pdf")

    allowed = await request(
        env,
        env.alice,
        "GET",
        f"/api/knowledge-bases/shared-open/documents/{open_id}/file",
        headers={"Range": "bytes=0-3"},
    )
    assert allowed.status_code == 206
    assert allowed.headers["content-range"] == "bytes 0-3/13"
    assert allowed.content == b"%PDF"

    hidden = await request(
        env,
        env.alice,
        "GET",
        f"/api/knowledge-bases/shared-hidden/documents/{hidden_id}/file",
        headers={"Range": "bytes=0-3"},
    )
    assert hidden.status_code == 404

    admin = await request(
        env,
        env.admin,
        "GET",
        f"/api/knowledge-bases/shared-hidden/documents/{hidden_id}/file",
        headers={"Range": "bytes=0-3"},
    )
    assert admin.status_code == 206
    assert admin.content == b"%PDF"


@pytest.mark.asyncio
async def test_admin_toggle_persists_and_applies_on_next_request(env) -> None:
    off = await request(
        env,
        env.admin,
        "PUT",
        "/api/knowledge-bases/shared-open/student-visibility",
        json={"visible_to_students": False},
    )
    assert off.status_code == 200
    assert off.json() == {
        "status": "success",
        "kb_name": "shared-open",
        "visible_to_students": False,
    }
    assert admin_kb_manager().get_kb_entry("shared-open")["visible_to_students"] is False

    hidden = await request(env, env.alice, "GET", "/api/kb-catalog/books")
    ids = {row["kb_id"] for row in hidden.json()["libraries"]}
    assert "admin:kb:shared-open" not in ids

    on = await request(
        env,
        env.admin,
        "PUT",
        "/api/knowledge-bases/shared-open/student-visibility",
        json={"visible_to_students": True},
    )
    assert on.status_code == 200
    visible = await request(env, env.alice, "GET", "/api/kb-catalog/books")
    ids = {row["kb_id"] for row in visible.json()["libraries"]}
    assert "admin:kb:shared-open" in ids


@pytest.mark.asyncio
async def test_toggle_is_admin_only(env) -> None:
    response = await request(
        env,
        env.alice,
        "PUT",
        "/api/knowledge-bases/shared-open/student-visibility",
        json={"visible_to_students": False},
    )
    assert response.status_code == 403
    entry = admin_kb_manager().get_kb_entry("shared-open") or {}
    assert entry.get("visible_to_students", True) is True


@pytest.mark.asyncio
async def test_read_endpoint_reports_the_flag(env) -> None:
    hidden = await request(
        env, env.admin, "GET", "/api/knowledge-bases/shared-hidden/student-visibility"
    )
    assert hidden.status_code == 200
    assert hidden.json()["visible_to_students"] is False

    open_ = await request(
        env, env.admin, "GET", "/api/knowledge-bases/shared-open/student-visibility"
    )
    assert open_.status_code == 200
    assert open_.json()["visible_to_students"] is True  # missing flag defaults to visible

    forbidden = await request(
        env, env.alice, "GET", "/api/knowledge-bases/shared-hidden/student-visibility"
    )
    assert forbidden.status_code == 403


@pytest.mark.asyncio
async def test_toggle_unknown_library_is_404(env) -> None:
    response = await request(
        env,
        env.admin,
        "PUT",
        "/api/knowledge-bases/no-such-library/student-visibility",
        json={"visible_to_students": False},
    )
    assert response.status_code == 404


def test_auto_registration_preserves_the_hidden_flag(mu_isolated_root, library_search) -> None:
    make_kb(admin_kb_base_dir(), "shared-x", library_search)
    manager = admin_kb_manager()
    set_flag("shared-x", False)

    manager._auto_register_kb("shared-x")
    assert manager.get_kb_entry("shared-x")["visible_to_students"] is False
