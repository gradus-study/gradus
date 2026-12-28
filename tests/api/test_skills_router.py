# MIT-licensed project file (not derived from DeepTutor sources).
"""HTTP behavior of the account and workspace skill API."""

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import auth, skills
from tests._support.auth import signed_session_token


def _headers(user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {signed_session_token(user)}"}


@pytest.fixture
def client(mu_isolated_root, make_user):
    make_user("alice", username="alice")
    make_user("bob", username="bob")
    from deeptutor.services.settings.interface_settings import (
        reset_request_accept_language,
        set_request_accept_language,
    )

    app = FastAPI()

    @app.middleware("http")
    async def request_language_context(request, call_next):
        token = set_request_accept_language(request.headers.get("accept-language"))
        try:
            return await call_next(request)
        finally:
            reset_request_accept_language(token)

    app.include_router(
        skills.router, prefix="/api/skills", dependencies=[Depends(auth.require_auth)]
    )
    with TestClient(app, raise_server_exceptions=False) as item:
        yield item, mu_isolated_root


def _skill(**extra):
    return {
        "name": "study-plan",
        "description": "A synthetic study plan",
        "content": "Break the task into small steps.",
        "tags": ["style"],
        **extra,
    }


def test_skills_require_authentication(client):
    item, _service = client
    assert item.get("/api/skills/list").status_code == 401
    assert item.post("/api/skills/create", json=_skill()).status_code == 401


def test_invalid_skill_input_returns_422_or_400_without_partial_storage(client):
    item, isolated_root = client

    missing_name = item.post(
        "/api/skills/create", headers=_headers("alice"), json={"description": "missing"}
    )
    assert missing_name.status_code == 422
    assert not list(isolated_root.rglob("study-plan"))

    invalid_name = item.post(
        "/api/skills/create", headers=_headers("alice"), json=_skill(name="../escape")
    )
    assert invalid_name.status_code == 400
    assert not list(isolated_root.rglob("study-plan"))


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        (
            "en-US",
            "Invalid skill tag “bad/tag”. Use lowercase letters, numbers, dashes, "
            "spaces, or underscores; it must start with a letter or number and be at "
            "most 32 characters.",
        ),
        (
            "zh-CN",
            "技能标签“bad/tag”不合规。请使用小写字母、数字、短横线、空格或下划线，且开头必须是字母或数字，最长 32 个字符。",
        ),
        (
            "ja-JP",
            "スキルタグ「bad/tag」は無効です。小文字、数字、ハイフン、空白、アンダースコアだけを使い、"
            "先頭は英字または数字にしてください。32文字以内です。",
        ),
    ],
)
def test_skill_save_rejects_invalid_tag_with_localized_error(client, language, expected):
    item, isolated_root = client

    response = item.post(
        "/api/skills/create",
        headers={**_headers("alice"), "Accept-Language": language},
        json=_skill(tags=["bad/tag"]),
    )

    assert response.status_code == 400
    assert response.json() == {"detail": expected}
    assert not list(isolated_root.rglob("study-plan"))


def test_loading_existing_skill_skips_invalid_tag(client):
    item, isolated_root = client
    skill_dir = isolated_root / "data" / "users" / "alice" / "user" / "workspace" / "skills" / "legacy"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: legacy\ndescription: Old skill\ntags: [style, bad/tag]\n---\n\nBody\n"
    )

    response = item.get("/api/skills/legacy", headers=_headers("alice"))

    assert response.status_code == 200
    assert response.json()["tags"] == ["style"]


def test_skill_save_rejects_empty_tag_with_sensible_error(client):
    item, isolated_root = client

    response = item.post(
        "/api/skills/create",
        headers={**_headers("alice"), "Accept-Language": "zh-CN"},
        json=_skill(tags=[""]),
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "技能标签不能为空。请填写小写字母、数字、短横线、空格或下划线，且开头必须是字母或数字，最长 32 个字符。"
    }
    assert not list(isolated_root.rglob("study-plan"))


def test_tag_routes_and_skill_updates_localize_invalid_tags(client):
    item, _isolated_root = client
    headers = {**_headers("alice"), "Accept-Language": "zh-CN"}
    expected = {
        "detail": (
            "技能标签“bad!tag”不合规。请使用小写字母、数字、短横线、空格或下划线，"
            "且开头必须是字母或数字，最长 32 个字符。"
        )
    }

    created = item.post(
        "/api/skills/tags/create", headers=headers, json={"name": "bad!tag"}
    )
    assert created.status_code == 400
    assert created.json() == expected

    valid_tag = item.post(
        "/api/skills/tags/create", headers=headers, json={"name": "exam"}
    )
    assert valid_tag.status_code == 200
    renamed = item.put(
        "/api/skills/tags/exam", headers=headers, json={"rename_to": "bad!tag"}
    )
    assert renamed.status_code == 400
    assert renamed.json() == expected

    deleted = item.delete("/api/skills/tags/bad!tag", headers=headers)
    assert deleted.status_code == 400
    assert deleted.json() == expected

    created_skill = item.post("/api/skills/create", headers=headers, json=_skill())
    assert created_skill.status_code == 200
    updated = item.put(
        "/api/skills/study-plan", headers=headers, json={"tags": ["bad!tag"]}
    )
    assert updated.status_code == 400
    assert updated.json() == expected


def test_skill_data_and_writes_are_isolated_between_accounts(client):
    item, isolated_root = client
    created = item.post("/api/skills/create", headers=_headers("alice"), json=_skill())
    assert created.status_code == 200, created.text
    skill_files = list(isolated_root.rglob("study-plan/SKILL.md"))
    assert len(skill_files) == 1
    assert "Break the task" in skill_files[0].read_text()

    hidden = item.get("/api/skills/study-plan", headers=_headers("bob"))
    assert hidden.status_code == 403
    assert (
        item.put(
            "/api/skills/study-plan",
            headers=_headers("bob"),
            json={"content": "changed"},
        ).status_code
        == 404
    )
    assert item.delete("/api/skills/study-plan", headers=_headers("bob")).status_code == 404

    owner = item.get("/api/skills/study-plan", headers=_headers("alice"))
    assert owner.status_code == 200
    assert "Break the task" in owner.json()["content"]


def test_skill_tags_and_rename_routes_use_real_account_storage(client):
    item, isolated_root = client
    headers = _headers("alice")

    assert (
        item.post("/api/skills/tags/create", headers=headers, json={"name": "exam"}).status_code
        == 200
    )
    created = item.post("/api/skills/create", headers=headers, json=_skill(tags=["exam"]))
    assert created.status_code == 200
    assert (
        item.put(
            "/api/skills/tags/exam", headers=headers, json={"rename_to": "revision"}
        ).status_code
        == 200
    )
    renamed = item.put(
        "/api/skills/study-plan",
        headers=headers,
        json={"rename_to": "weekly-plan", "tags": ["revision"], "content": "Updated."},
    )
    assert renamed.status_code == 200
    assert (
        item.get("/api/skills/list", headers=headers).json()["skills"][0]["name"] == "weekly-plan"
    )
    assert item.delete("/api/skills/tags/revision", headers=headers).status_code == 200
    assert not list(isolated_root.rglob("study-plan/SKILL.md"))
    assert "Updated." in next(isolated_root.rglob("weekly-plan/SKILL.md")).read_text()


def test_another_account_cannot_change_or_delete_a_skill_but_manages_its_own_tags(client):
    item, isolated_root = client
    owner = _headers("alice")
    other = _headers("bob")
    item.post("/api/skills/create", headers=owner, json=_skill())
    before = next(isolated_root.rglob("study-plan/SKILL.md")).read_text()

    assert item.get("/api/skills/no-such-skill", headers=other).status_code == 403
    assert (
        item.post("/api/skills/tags/create", headers=other, json={"name": "private"}).status_code
        == 200
    )
    assert (
        item.put("/api/skills/study-plan", headers=other, json={"content": "stolen"}).status_code
        == 404
    )
    assert (
        item.put(
            "/api/skills/tags/private", headers=other, json={"rename_to": "renamed"}
        ).status_code
        == 200
    )
    assert item.delete("/api/skills/study-plan", headers=other).status_code == 404
    assert next(isolated_root.rglob("study-plan/SKILL.md")).read_text() == before


def test_builtin_skill_is_visible_but_ordinary_account_cannot_modify_it(client):
    item, _isolated_root = client
    builtin = "docx"
    detail = item.get(f"/api/skills/{builtin}", headers=_headers("alice"))
    assert detail.status_code == 200
    assert detail.json()["read_only"] is True
    assert (
        item.put(
            f"/api/skills/{builtin}", headers=_headers("alice"), json={"content": "changed"}
        ).status_code
        == 403
    )
    assert item.delete(f"/api/skills/{builtin}", headers=_headers("alice")).status_code == 403
    assert item.get(f"/api/skills/{builtin}", headers=_headers("alice")).json() == detail.json()


def test_skill_workspace_stores_and_reads_only_from_the_selected_workspace(client):
    item, _isolated_root = client
    from deeptutor.access.account import resolve_user
    from deeptutor.multi_user.paths import user_context
    from deeptutor.services.workspace import get_content_workspace_service

    with user_context(resolve_user("alice")):
        workspace_id = get_content_workspace_service().create_workspace("Selected")["workspace_id"]

    created = item.post(
        "/api/skills/create",
        headers=_headers("alice"),
        params={"skill_workspace": workspace_id},
        json=_skill(name="workspace-only", content="Workspace body"),
    )
    assert created.status_code == 200, created.text
    detail = item.get(
        "/api/skills/workspace-only",
        headers=_headers("alice"),
        params={"skill_workspace": workspace_id},
    )
    assert "Workspace body" in detail.json()["content"]

    def names(**params):
        listed = item.get("/api/skills/list", headers=_headers("alice"), params=params)
        return {skill["name"] for skill in listed.json()["skills"]}

    assert "workspace-only" in names(skill_workspace=workspace_id)
    assert "workspace-only" not in names()


def test_skill_workspace_cannot_be_used_by_another_account(client):
    item, _isolated_root = client
    from deeptutor.access.account import resolve_user
    from deeptutor.multi_user.paths import user_context
    from deeptutor.services.workspace import get_content_workspace_service

    with user_context(resolve_user("alice")):
        workspace_id = get_content_workspace_service().create_workspace("Alice only")[
            "workspace_id"
        ]
    created = item.post(
        "/api/skills/create",
        headers=_headers("alice"),
        params={"skill_workspace": workspace_id},
        json=_skill(name="private-workspace", content="Alice content"),
    )
    assert created.status_code == 200

    refused = item.get(
        "/api/skills/private-workspace",
        headers=_headers("bob"),
        params={"skill_workspace": workspace_id},
    )
    assert refused.status_code == 404
    detail = item.get(
        "/api/skills/private-workspace",
        headers=_headers("alice"),
        params={"skill_workspace": workspace_id},
    )
    assert "Alice content" in detail.json()["content"]


def test_skill_create_and_rename_conflicts_keep_the_original_content(client):
    item, _isolated_root = client
    headers = _headers("alice")
    first = item.post(
        "/api/skills/create",
        headers=headers,
        json=_skill(name="first", content="First content"),
    )
    second = item.post(
        "/api/skills/create",
        headers=headers,
        json=_skill(name="second", content="Second content"),
    )
    assert first.status_code == second.status_code == 200

    duplicate = item.post(
        "/api/skills/create",
        headers=headers,
        json=_skill(name="first", content="Overwrite attempt"),
    )
    assert duplicate.status_code == 409
    assert "First content" in item.get("/api/skills/first", headers=headers).json()["content"]

    rename = item.put(
        "/api/skills/second",
        headers=headers,
        json={"rename_to": "first", "content": "Rename attempt"},
    )
    assert rename.status_code == 409
    assert "First content" in item.get("/api/skills/first", headers=headers).json()["content"]
    assert "Second content" in item.get("/api/skills/second", headers=headers).json()["content"]
