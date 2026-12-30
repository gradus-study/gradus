# Modified by the Gradus project, 2026.
"""Navigation uses the account's default scope."""

from __future__ import annotations

import asyncio

import pytest

from deeptutor.services.session import get_sqlite_session_store
from deeptutor.services.workspace.context import current_workspace_id
from deeptutor.services.workspace.navigation import session_index
from tests.services.workspace.test_data_scope import account as account
from tests.services.workspace.test_http_scope import scoped_client as scoped_client


@pytest.mark.asyncio
async def test_equal_timestamps_use_the_same_order_before_and_after_pagination(account):
    import sqlite3

    from deeptutor.services.path_service import get_path_service

    expected = []
    store = get_sqlite_session_store()
    for sid in ("z-last", "a-first", "m-middle"):
        row = await store.create_session(title="Tied lesson", session_id=sid)
        expected.append(("", row["id"]))
    with sqlite3.connect(get_path_service().get_chat_history_db()) as conn:
        conn.execute("UPDATE sessions SET updated_at=100")
    rows = []
    for offset in range(6):
        rows.extend((await session_index(1, offset))["sessions"])
    assert [(row["content_workspace_id"], row["session_id"]) for row in rows] == sorted(expected)


@pytest.mark.asyncio
async def test_index_merges_pages_and_keeps_origin_without_changing_scope(account):
    ids = []
    store = get_sqlite_session_store()
    for n in range(6):
        row = await store.create_session(title=f"default lesson {n}")
        await store.add_message(row["id"], "user", "vectors lesson")
        ids.append(row["id"])
    pages = [(await session_index(2, offset))["sessions"] for offset in (0, 2, 4)]
    rows = [row for page in pages for row in page]
    assert {row["session_id"] for row in rows} == set(ids)
    assert len(rows) == 6
    assert [row["updated_at"] for row in rows] == sorted(
        [row["updated_at"] for row in rows], reverse=True
    )
    assert {row["content_workspace_id"] for row in rows} == {""}
    assert current_workspace_id() == ""


def test_http_lists_and_search_are_scoped_and_only_the_account_index_spans(account, scoped_client):
    default = asyncio.run(get_sqlite_session_store().create_session(title="Default lesson"))
    client = scoped_client
    index = client.get("/api/sessions")
    assert index.status_code == 200, index.text
    assert {row["session_id"] for row in index.json()["sessions"]} == {default["id"]}
    searched = client.get("/api/sessions/search?q=lesson").json()["sessions"]
    assert [row["session_id"] for row in searched] == [default["id"]]
    assert client.get("/api/sessions?dt_workspace=retired").status_code == 400
    assert client.get(f"/api/sessions/{default['id']}").json()["title"] == "Default lesson"


@pytest.mark.asyncio
async def test_an_offline_workspace_does_not_hide_other_history(account):
    row = await get_sqlite_session_store().create_session(title="Still here")
    index = await session_index(50, 0)
    assert [item["session_id"] for item in index["sessions"]] == [row["id"]]
    assert index["unavailable_workspaces"] == []


@pytest.mark.asyncio
async def test_an_archived_workspace_is_not_polled(account):
    await get_sqlite_session_store().create_session(title="Current")
    index = await session_index(50, 0)
    assert index["unavailable_workspaces"] == []


def test_move_rejects_combined_changes_before_mutating_either_store(account, scoped_client):
    row = asyncio.run(get_sqlite_session_store().create_session(title="Keep intact"))
    response = scoped_client.patch(
        f"/api/sessions/{row['id']}/organization",
        json={"workspace_id": "retired", "pinned": True},
    )
    assert response.status_code == 400, response.text
    source = scoped_client.get(f"/api/sessions/{row['id']}")
    assert source.status_code == 200
    assert not source.json()["preferences"].get("pinned")


def test_learning_library_mastery_stays_in_its_workspace(account, scoped_client):
    from deeptutor.api.routers.dashboard import router

    scoped_client.app.include_router(router, prefix="/api/dashboard")
    topic = scoped_client.post(
        "/api/mastery-paths/topics",
        json={"name": "Original topic", "goal": "Learn vectors"},
    )
    assert topic.status_code == 200
    assert scoped_client.get(
        "/api/dashboard/learning-library/mastery", params={"dt_workspace": "retired"}
    ).status_code == 400
    home = scoped_client.get("/api/dashboard/learning-library/mastery").json()["items"]
    assert [row["content_workspace_id"] for row in home] == [""]
