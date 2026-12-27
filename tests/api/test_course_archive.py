"""Archive and restore a course through the REST API.

Reuses the course identity harness (offline, in-process app, per-user temporary learning root).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.learning_data import LearningDataReader
from deeptutor.learning.storage import LearningStore
from tests.acceptance.course_identity.harness import CourseEnv, build_env, error_code, one

pytestmark = pytest.mark.asyncio


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CourseEnv]:
    yield build_env(monkeypatch, tmp_path)


async def _ids(env: CourseEnv, path: str, key: str, **params) -> list[str]:
    response = await env.api.get(path, params=params)
    assert response.status_code == 200, response.text
    return [
        row["course_id"] if key == "courses" else row["path_id"] for row in response.json()[key]
    ]


async def _archive(env: CourseEnv, course_id: str):
    return await env.api.post(f"/api/courses/{course_id}/archive")


async def test_archive_hides_course_and_default_path_then_restore(course_env: CourseEnv) -> None:
    env = course_env
    keep = await env.create_course("微观经济学", "physics")
    gone = await env.create_course("线性代数", "math")

    response = await _archive(env, gone["course_id"])
    assert response.status_code == 200, response.text
    archived = response.json()["course"]
    assert archived["status"] == "archived"
    assert archived["revision"] == gone["revision"] + 1

    assert await _ids(env, "/api/courses", "courses") == [keep["course_id"]]
    assert await _ids(env, "/api/courses", "courses", status="archived") == [gone["course_id"]]
    both = await _ids(env, "/api/courses", "courses", status="")
    assert set(both) == {keep["course_id"], gone["course_id"]}

    # The default path follows the course out of every path list ...
    assert await _ids(env, "/api/mastery-paths/topics", "topics") == [keep["path_id"]]
    assert await _ids(env, "/api/mastery-paths/topics/index", "topics") == [keep["path_id"]]
    progress = await env.api.get("/api/mastery-paths/progress")
    assert [s["book_id"] for s in progress.json()["summaries"]] == [keep["path_id"]]
    # ... and an option lists the archived ones.
    assert await _ids(env, "/api/mastery-paths/topics", "topics", status="archived") == [
        gone["path_id"]
    ]
    assert await _ids(env, "/api/mastery-paths/topics/index", "topics", status="archived") == [
        gone["path_id"]
    ]
    progress = await env.api.get("/api/mastery-paths/progress", params={"include_archived": True})
    assert {s["book_id"] for s in progress.json()["summaries"]} == {
        keep["path_id"],
        gone["path_id"],
    }
    bad = await env.api.get("/api/mastery-paths/topics", params={"status": "bogus"})
    assert bad.status_code == 422

    # Restore brings both back; the course is the same row (name never freed).
    restored = await env.api.post(f"/api/courses/{gone['course_id']}/restore")
    assert restored.status_code == 200, restored.text
    assert restored.json()["course"]["status"] == "active"
    assert restored.json()["course"]["path_id"] == gone["path_id"]
    assert set(await _ids(env, "/api/courses", "courses")) == {keep["course_id"], gone["course_id"]}
    assert set(await _ids(env, "/api/mastery-paths/topics", "topics")) == {
        keep["path_id"],
        gone["path_id"],
    }


async def test_archive_and_restore_are_idempotent(course_env: CourseEnv) -> None:
    env = course_env
    course = await env.create_course("线性代数", "math")
    first = (await _archive(env, course["course_id"])).json()["course"]
    second = (await _archive(env, course["course_id"])).json()["course"]
    assert second["revision"] == first["revision"], "a repeated archive is not a new edit"
    restored = (await env.api.post(f"/api/courses/{course['course_id']}/restore")).json()["course"]
    again = (await env.api.post(f"/api/courses/{course['course_id']}/restore")).json()["course"]
    assert again["revision"] == restored["revision"]
    assert again["status"] == "active"


async def test_archived_name_stays_taken(course_env: CourseEnv) -> None:
    env = course_env
    course = await env.create_course("线性代数", "math", aliases=["线代"])
    await _archive(env, course["course_id"])
    duplicate = await env.create_course("线性代数", "math", status_code=409)
    assert duplicate["detail"]["code"] == "course_exists"
    alias = await env.api.post(
        "/api/courses", json={"discipline": "math", "canonical_name": "线代"}
    )
    assert alias.status_code == 409
    found = await env.api.post(
        "/api/courses/lookup", json={"name": "线性代数", "discipline": "math"}
    )
    assert found.json()["exact"]["course_id"] == course["course_id"]


async def test_default_path_delete_still_refused_when_archived(course_env: CourseEnv) -> None:
    env = course_env
    course = await env.create_course("线性代数", "math")
    await _archive(env, course["course_id"])
    response = await env.api.delete(f"/api/mastery-paths/progress/{course['path_id']}")
    assert response.status_code == 409
    assert error_code(response) == "course_path_protected"
    assert env.db_path.exists()
    assert one(
        env.db_path, "SELECT 1 AS n FROM mastery_paths WHERE path_id = ?", (course["path_id"],)
    )


async def test_archived_course_data_is_kept_and_still_feeds_the_profile(
    course_env: CourseEnv,
) -> None:
    env = course_env
    course = await env.create_course("线性代数", "math")
    store = LearningStore(root=env.root)
    with store._connect() as conn:
        conn.execute(
            """
            INSERT INTO tm_events (event_id, schema, producer, course_id, path_id, session_id, turn_id,
                seq, event_type, payload_json, voided, supersede_keep, created_at)
            VALUES ('e1', 'dt.v1', 'dt', ?, ?, 's1', 't1', 1000, ?, '{}', 0, 0, 1.0)
            """,
            (course["course_id"], course["path_id"], store_event_type()),
        )
        conn.commit()
    reader = LearningDataReader(store)
    assert len(reader.events(course_id=course["course_id"])) == 1

    await _archive(env, course["course_id"])

    assert len(reader.events(course_id=course["course_id"])) == 1, "profile data survives archiving"
    assert store.load(course["path_id"]) is not None, "mastery state survives archiving"
    assert CourseStore(store).get_course(course["course_id"]).status == "archived"


def store_event_type() -> str:
    from deeptutor.learning.learning_data_vocabulary import LearningDataVocabulary

    return LearningDataVocabulary.DT_EVENT_TYPES[0]


async def test_archived_course_is_not_offered_to_new_conversations(course_env: CourseEnv) -> None:
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    other = await env.create_course("数据结构", "cs")
    env.jev.probs = {"线性代数": 0.95, "数据结构": 0.05}
    await _archive(env, linalg["course_id"])

    turn = await env.turns.send(None, "请讲讲线性代数里的特征值分解")
    binding = await env.binding(turn.session_id)
    assert binding is None or binding["course_id"] != linalg["course_id"]
    offered = " ".join(
        question.get("instructions", "")
        for body in env.jev.noul_bodies
        for question in body["questions"].values()
    )
    assert "线性代数" not in offered, "an archived course is never put to JEV"
    assert "数据结构" in offered
    assert other["course_id"]


async def test_archive_authorization_is_per_owner(
    course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Courses live in the caller's own learning root: another user cannot see or archive them."""
    env = course_env
    mine = await env.create_course("线性代数", "math")

    other_workspace = tmp_path / "other_user"
    other_workspace.mkdir()
    monkeypatch.setattr(
        "deeptutor.learning.storage.get_path_service",
        lambda: SimpleNamespace(get_workspace_dir=lambda: other_workspace),
    )
    for action in ("archive", "restore"):
        response = await env.api.post(f"/api/courses/{mine['course_id']}/{action}")
        assert response.status_code == 404, response.text
        assert error_code(response) == "course_not_found"
    assert await _ids(env, "/api/courses", "courses", status="") == []

    monkeypatch.setattr(
        "deeptutor.learning.storage.get_path_service",
        lambda: SimpleNamespace(get_workspace_dir=lambda: env.workspace),
    )
    assert (await env.api.get("/api/courses")).json()["courses"][0]["status"] == "active"


async def test_archive_unknown_course_is_404(course_env: CourseEnv) -> None:
    response = await course_env.api.post("/api/courses/crs_missing/archive")
    assert response.status_code == 404


async def test_patch_status_also_hides_the_path(course_env: CourseEnv) -> None:
    env = course_env
    course = await env.create_course("线性代数", "math")
    response = await env.api.patch(
        f"/api/courses/{course['course_id']}",
        json={"revision": course["revision"], "status": "archived"},
    )
    assert response.status_code == 200, response.text
    assert await _ids(env, "/api/mastery-paths/topics", "topics") == []
