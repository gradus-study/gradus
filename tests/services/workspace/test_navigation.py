# Modified by the Gradus project, 2026.
"""Navigation reads one workspace; only the account index (Settings) spans them."""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.services.session import get_sqlite_session_store
from deeptutor.services.workspace.context import current_workspace_id, workspace_context
from deeptutor.services.workspace.navigation import session_index
from tests.services.workspace.test_data_scope import account as account
from tests.services.workspace.test_http_scope import scoped_client as scoped_client


@pytest.mark.asyncio
async def test_equal_timestamps_use_the_same_order_before_and_after_pagination(account):
    import sqlite3

    from deeptutor.services.path_service import get_path_service

    target = account.create_workspace("Tied timestamps")["workspace_id"]
    expected = []
    for scope in ("", target):
        with workspace_context(scope):
            store = get_sqlite_session_store()
            for sid in ("z-last", "a-first", "m-middle"):
                row = await store.create_session(title="Tied lesson", session_id=sid)
                expected.append((scope, row["id"]))
            with sqlite3.connect(get_path_service().get_chat_history_db()) as conn:
                conn.execute("UPDATE sessions SET updated_at=100")
    rows = []
    for offset in range(6):
        rows.extend((await session_index(1, offset))["sessions"])
    assert [(row["content_workspace_id"], row["session_id"]) for row in rows] == sorted(expected)


@pytest.mark.asyncio
async def test_index_merges_pages_and_keeps_origin_without_changing_scope(account):
    a = account.create_workspace("A")["workspace_id"]
    ids = []
    for scope in ("", a):
        with workspace_context(scope):
            store = get_sqlite_session_store()
            for n in range(3):
                row = await store.create_session(title=f"{scope or 'default'} lesson {n}")
                await store.add_message(row["id"], "user", "vectors lesson")
                ids.append(row["id"])
    with workspace_context(a):
        pages = [(await session_index(2, offset))["sessions"] for offset in (0, 2, 4)]
        rows = [row for page in pages for row in page]
        assert {row["session_id"] for row in rows} == set(ids)
        assert len(rows) == 6
        assert [row["updated_at"] for row in rows] == sorted(
            [row["updated_at"] for row in rows], reverse=True
        )
        assert {row["content_workspace_id"] for row in rows} == {"", a}
        assert current_workspace_id() == a


def test_http_lists_and_search_are_scoped_and_only_the_account_index_spans(account, scoped_client):
    a = account.create_workspace("A")["workspace_id"]
    with workspace_context(""):
        default = asyncio.run(get_sqlite_session_store().create_session(title="Default lesson"))
    with workspace_context(a):
        custom = asyncio.run(get_sqlite_session_store().create_session(title="Custom lesson"))
    client = scoped_client
    index = client.get(f"/api/sessions?all_workspaces=true&dt_workspace={a}")
    assert index.status_code == 200, index.text
    assert {row["session_id"] for row in index.json()["sessions"]} == {default["id"], custom["id"]}
    scoped = client.get(f"/api/sessions?dt_workspace={a}").json()["sessions"]
    assert [(row["session_id"], row["content_workspace_id"]) for row in scoped] == [
        (custom["id"], a)
    ]
    searched = client.get(f"/api/sessions/search?q=lesson&dt_workspace={a}").json()["sessions"]
    assert [row["session_id"] for row in searched] == [custom["id"]]
    assert client.get(f"/api/sessions/{default['id']}?dt_workspace={a}").status_code == 404
    assert (
        client.patch(
            f"/api/sessions/{default['id']}?dt_workspace={a}", json={"title": "Wrong"}
        ).status_code
        == 404
    )
    assert (
        client.get(f"/api/sessions/{default['id']}?dt_workspace=").json()["title"]
        == "Default lesson"
    )


@pytest.mark.asyncio
async def test_an_offline_workspace_does_not_hide_other_history(account):
    offline = account.create_workspace("Offline")
    from pathlib import Path

    Path(offline["path"]).rename(Path(offline["path"]).with_name("offline-moved"))
    with workspace_context(""):
        row = await get_sqlite_session_store().create_session(title="Still here")
    index = await session_index(50, 0)
    assert [item["session_id"] for item in index["sessions"]] == [row["id"]]
    assert offline["workspace_id"] in index["unavailable_workspaces"]


@pytest.mark.asyncio
async def test_an_archived_workspace_is_not_polled(account):
    from pathlib import Path

    archived = account.create_workspace("Archived")
    Path(archived["path"]).rename(Path(archived["path"]).with_name("archived-moved"))
    account.update_workspace(archived["workspace_id"], archived=True)
    index = await session_index(50, 0)
    assert archived["workspace_id"] not in index["unavailable_workspaces"]


def test_move_rejects_combined_changes_before_mutating_either_store(account, scoped_client):
    target = account.create_workspace("Target")["workspace_id"]
    with workspace_context(""):
        row = asyncio.run(get_sqlite_session_store().create_session(title="Keep intact"))
    response = scoped_client.patch(
        f"/api/sessions/{row['id']}/organization?dt_workspace=",
        json={"workspace_id": target, "pinned": True},
    )
    assert response.status_code == 400, response.text
    assert "separately" in response.json()["detail"]
    source = scoped_client.get(f"/api/sessions/{row['id']}?dt_workspace=")
    assert source.status_code == 200
    assert not source.json()["preferences"].get("pinned")
    assert scoped_client.get(f"/api/sessions/{row['id']}?dt_workspace={target}").status_code == 404


def test_learning_library_mastery_stays_in_its_workspace(account, scoped_client):
    from deeptutor.api.routers.dashboard import router

    scoped_client.app.include_router(router, prefix="/api/dashboard")
    target = account.create_workspace("Destination")["workspace_id"]
    topic = scoped_client.post(
        "/api/mastery-paths/topics?dt_workspace=",
        json={"name": "Original topic", "goal": "Learn vectors"},
    )
    assert topic.status_code == 200
    elsewhere = scoped_client.get(
        "/api/dashboard/learning-library/mastery", params={"dt_workspace": target}
    )
    assert elsewhere.status_code == 200
    assert elsewhere.json()["items"] == []
    home = scoped_client.get(
        "/api/dashboard/learning-library/mastery", params={"dt_workspace": ""}
    ).json()["items"]
    assert [row["content_workspace_id"] for row in home] == [""]
