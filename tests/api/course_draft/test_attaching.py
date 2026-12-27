# MIT-licensed project file (not derived from DeepTutor sources).
"""What the first build attaches, and what a withdrawn library leaves behind."""

from __future__ import annotations

import pytest

from deeptutor.capabilities.mastery.tools import MasteryBuildTool
from deeptutor.core.errors import AccessError
from deeptutor.learning.course_draft import (
    SOURCE_LABEL_MAX_CHARS,
    CourseDraft,
)
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.storage import LearningStore
from tests.api.course_draft.conftest import (
    STUDENT,
    CourseEnv,
    add_book,
    build,
    candidates_of,
    chapter,
    create_course,
    shelve,
    status_of,
    tool_kwargs,
)
from tests.casdoor_fake import lose_connection


@pytest.mark.asyncio
async def test_course_api_keeps_kb_pairs_and_flags_legacy_rows(env: CourseEnv):
    books = [
        {"kb_name": kb, "document_key": "nested/book.pdf", "unresolved": False}
        for kb in ("admin:kb:a", "user:kb:a")
    ]
    response = await env.api.post(
        "/api/courses",
        json={
            "discipline": "math",
            "canonical_name": "Synthetic references",
            "books": books,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["course"]["books"] == books
    response = await env.api.post(
        "/api/courses",
        json={
            "discipline": "math",
            "canonical_name": "Legacy references",
            "books": ["missing.pdf"],
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["course"]["books"] == [
        {"kb_name": None, "document_key": "missing.pdf", "unresolved": True}
    ]
    response = await env.api.get("/api/courses")
    listed = {course["canonical_name"]: course["books"] for course in response.json()["courses"]}
    assert listed["Synthetic references"] == books
    assert listed["Legacy references"][0]["unresolved"] is True


@pytest.mark.asyncio
async def test_first_build_attaches_defaults_and_confirm_changes_only_the_status(
    env: CourseEnv,
) -> None:
    """Defaults attach at the first build; confirm leaves sources and books alone."""
    path_id = await create_course(
        env,
        sources=[
            {"kind": "goal", "label": "Learning goal", "excerpt": "掌握线性代数的特征值"},
            {"kind": "book", "source_id": "bk-a", "label": "Book A"},
        ],
    )
    created = CourseDraft.build_draft(LearningStore(), path_id)["course"]
    assert created["books"] == [{"kb_name": None, "document_key": "bk-a", "unresolved": True}], (
        "creation attaches nothing beyond the wizard's sources"
    )
    built = await MasteryBuildTool().execute(
        **tool_kwargs(
            path_id,
            modules=[chapter("M", "特征值")],
        )
    )
    assert built.success, built.content
    course = CourseDraft.build_draft(LearningStore(), path_id)["course"]
    assert course["path_status"] == "designing"
    topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()
    attached = {(s["kind"], s["source_id"]) for s in topic["sources"]}
    assert ("file", "la") in attached and ("file", "la2") in attached
    assert ("file", "u1") not in attached, "uploads stay unchecked unless the learner checks them"
    assert {book["document_key"] for book in course["books"]} >= {"bk-a", "la", "la2"}

    again = await MasteryBuildTool().execute(
        **tool_kwargs(
            path_id,
            modules=[chapter("M2", "行列式")],
        )
    )
    assert again.success, again.content
    toggled = next(
        c
        for g in CourseDraft.build_draft(LearningStore(), path_id)["groups"]
        for c in g["candidates"]
        if c["source_id"] == "la2"
    )
    off = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{toggled['id']}",
        json={"checked": False},
    )
    assert off.status_code == 200, off.text
    before_topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()["sources"]
    before_books = CourseDraft.build_draft(LearningStore(), path_id)["course"]["books"]
    assert "la2" not in {book["document_key"] for book in before_books}, (
        "a later build must not re-attach what the learner unchecked"
    )

    response = await env.api.post(f"/api/courses/{course['course_id']}/confirm")
    assert response.status_code == 200, response.text
    assert response.json()["course"]["path_status"] == "final"
    assert response.json()["course"]["books"] == before_books
    after_topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()["sources"]
    assert [s["id"] for s in after_topic] == [s["id"] for s in before_topic]


@pytest.mark.asyncio
async def test_after_the_first_build_checked_means_attached(env: CourseEnv) -> None:
    path_id = await create_course(env)
    before = candidates_of(path_id)
    assert before["la"]["checked"] and not before["la"]["attached"]
    await build(path_id)
    after = candidates_of(path_id)
    assert after["la"]["checked"] and after["la"]["attached"]
    # Detach behind the card's back: a default must not reappear as checked.
    source = next(s for s in LearningStore().get_topic(path_id).sources if s.source_id == "la")
    response = await env.api.delete(
        f"/api/mastery-paths/topics/{path_id}/draft/sources/{source.id}"
    )
    assert response.status_code == 200, response.text
    assert candidates_of(path_id)["la"]["checked"] is False


@pytest.mark.asyncio
async def test_first_build_attaches_exactly_the_pre_build_checked_set(env: CourseEnv) -> None:
    """The outline's module names would re-rank the textbooks, but the first build
    attaches what the card showed before it."""
    shelve(
        env.libraries,
        "eig_tb",
        {"eig": ("book", "Eigenvalue Methods Handbook", "")},
        purpose="textbook",
    )
    path_id = await create_course(env)
    before = {k for k, c in candidates_of(path_id).items() if c["checked"]}
    assert "eig" not in before, "no evidence before the outline exists"
    modules = [chapter("Eigenvalue methods", "Eigenvalue handbook drills")]
    await build(path_id, modules)
    attached = {
        s.source_id
        for s in LearningStore().get_topic(path_id).sources
        if (s.metadata or {}).get("course_draft_candidate")
    }
    assert attached == before == {"la", "la2"}
    assert "eig" not in attached


@pytest.mark.asyncio
async def test_a_legacy_draft_with_an_outline_does_not_attach_and_can_confirm(
    env: CourseEnv,
) -> None:
    body = {
        "goal": "掌握线性代数的特征值",
        "sources": [{"kind": "goal", "label": "Learning goal", "excerpt": "x"}],
        "modules": [
            {
                "name": "M",
                "knowledge_points": [
                    {
                        "name": "特征值",
                        "type": "concept",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
        "course": {"discipline": "math", "canonical_name": "线代旧课"},
    }
    created = (await env.api.post("/api/mastery-paths/topics", json=body)).json()
    path_id = created["path_id"]

    store = CourseStore(LearningStore())
    course = store.course_for_path(path_id)
    with store._write() as conn:  # a legacy course still marked draft
        conn.execute("UPDATE tm_courses SET path_status = 'draft' WHERE path_id = ?", (path_id,))
    await build(path_id)
    assert store.course_for_path(path_id).path_status == "designing"
    assert not any(s.source_id == "la" for s in LearningStore().get_topic(path_id).sources)
    with store._write() as conn:
        conn.execute("UPDATE tm_courses SET path_status = 'draft' WHERE path_id = ?", (path_id,))
    confirmed = await env.api.post(f"/api/courses/{course.course_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["course"]["path_status"] == "final"


@pytest.mark.asyncio
async def test_status_shows_each_candidates_attached_state(env: CourseEnv) -> None:
    path_id = await create_course(env)
    before = {
        i["source"]["source_id"]: i
        for i in (await status_of(path_id))["material_candidates"]["items"]
    }
    assert before["la"]["checked"] is True and before["la"]["attached"] is False
    await build(path_id)
    after = {
        i["source"]["source_id"]: i
        for i in (await status_of(path_id))["material_candidates"]["items"]
    }
    assert after["la"]["attached"] is True
    assert (
        "attached=true is the only proof" in (await status_of(path_id))["material_candidates_note"]
    )


@pytest.mark.asyncio
async def test_a_failed_first_attach_is_retried(env: CourseEnv, monkeypatch) -> None:
    path_id = await create_course(env)
    real = CourseDraft.materialize_checked

    def broken(store, pid):
        raise RuntimeError("library offline")

    # Stands for any failure while the books are attached; an outage has its own test below.
    monkeypatch.setattr(CourseDraft, "materialize_checked", staticmethod(broken))
    await build(path_id)
    assert not any(
        (s.metadata or {}).get("course_draft_candidate")
        for s in LearningStore().get_topic(path_id).sources
    )
    monkeypatch.setattr(CourseDraft, "materialize_checked", staticmethod(real))
    draft = CourseDraft.build_draft(
        LearningStore(), path_id
    )  # the draft GET retries while designing
    attached = {(a["kind"], a["source_id"]) for a in draft["attached"]}
    assert ("file", "la") in attached


@pytest.mark.asyncio
async def test_retry_attaches_remaining_defaults_after_a_learner_toggle(
    env: CourseEnv, monkeypatch
) -> None:
    """Learner choices do not block the retry; they still decide what attaches."""
    path_id = await create_course(env)
    la2 = candidates_of(path_id)["la2"]
    off = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{la2['id']}", json={"checked": False}
    )
    assert off.status_code == 200, off.text
    real = CourseDraft.materialize_checked

    def broken(store, pid):
        raise RuntimeError("library offline")

    # Stands for any failure while the books are attached; an outage has its own test below.
    monkeypatch.setattr(CourseDraft, "materialize_checked", staticmethod(broken))
    await build(path_id)
    monkeypatch.setattr(CourseDraft, "materialize_checked", staticmethod(real))
    draft = CourseDraft.build_draft(LearningStore(), path_id)
    attached = {a["source_id"] for a in draft["attached"]}
    assert "la" in attached, "the remaining default attaches on retry"
    assert "la2" not in attached, "the learner's uncheck still applies"
    assert CourseDraft._attempts(LearningStore(), path_id) is None


@pytest.mark.asyncio
async def test_retries_stop_after_three_attempts(env: CourseEnv, monkeypatch) -> None:
    path_id = await create_course(env)
    calls = []

    def broken(store, pid):
        calls.append(pid)
        raise RuntimeError("library offline")

    # Stands for any failure while the books are attached; an outage has its own test below.
    monkeypatch.setattr(CourseDraft, "materialize_checked", staticmethod(broken))
    await build(path_id)
    for _ in range(5):
        CourseDraft.build_draft(LearningStore(), path_id)
    assert len(calls) == 3
    assert CourseDraft._attempts(LearningStore(), path_id) is None


@pytest.mark.asyncio
async def test_build_draft_retry_pending_attach_handles_long_candidate_title(
    env: CourseEnv,
) -> None:
    long_title = "Long Textbook Title " * 20
    assert len(long_title) > SOURCE_LABEL_MAX_CHARS
    shelve(
        env.libraries,
        "long_tb",
        {"long-title.pdf": ("book", long_title, "math")},
        purpose="textbook",
    )
    path_id = await create_course(env)
    store = LearningStore()
    # The first attachment, at the build, failed.
    CourseStore(store).advance_on_build(path_id)
    CourseDraft._set_attempts(store, path_id, 1)

    payload = CourseDraft.build_draft(store, path_id)

    assert CourseDraft._attempts(store, path_id) is None
    [attached] = [s for s in payload["attached"] if s["source_id"] == "long-title.pdf"]
    assert attached["label"] == long_title[:SOURCE_LABEL_MAX_CHARS].strip()
    topic = store.get_topic(path_id)
    assert any(s.source_id == "long-title.pdf" for s in topic.sources)


@pytest.mark.asyncio
async def test_a_library_revoked_before_the_build_is_not_attached(env: CourseEnv) -> None:
    path_id = await create_course(env)
    assert candidates_of(path_id)["la"]["checked"]
    env.libraries.revoke(STUDENT, env.shelf["math_tb"].ref)

    await build(path_id)

    attached = {s.source_id for s in LearningStore().get_topic(path_id).sources}
    assert "la" not in attached and "la2" in attached


@pytest.mark.asyncio
async def test_a_revoked_library_leaves_the_draft_working(env: CourseEnv) -> None:
    path_id = await create_course(env)
    await build(path_id)
    la = candidates_of(path_id)["la"]
    assert la["attached"]

    env.libraries.revoke(STUDENT, env.shelf["math_tb"].ref)

    response = await env.api.get(f"/api/mastery-paths/topics/{path_id}/draft")
    assert response.status_code == 200, response.text
    draft = response.json()
    offered = {c["source_id"] for g in draft["groups"] for c in g["candidates"]}
    assert "la" not in offered and "la2" in offered
    listed = (await status_of(path_id))["material_candidates"]["items"]
    assert "math_tb" not in {item["kb_name"] for item in listed}
    # The outline and the note of what was attached stay; it is no candidate any more.
    assert [m["name"] for m in draft["outline"]] == ["M"]
    [kept] = [s for s in draft["attached"] if s["source_id"] == "la"]
    assert (kept["candidate_id"], kept["kb_name"]) == (None, "math_tb")
    toggled = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{la['id']}", json={"checked": True}
    )
    assert toggled.status_code == 404, toggled.text
    picked = await add_book(
        env, path_id, kb_id="admin:kb:math_tb", document_key="la", title="Again"
    )
    assert picked.status_code == 403, picked.text
    # It can still be taken off.
    removed = await env.api.delete(
        f"/api/mastery-paths/topics/{path_id}/draft/sources/{kept['id']}"
    )
    assert removed.status_code == 200, removed.text
    assert "la" not in {s["source_id"] for s in removed.json()["attached"]}


@pytest.mark.asyncio
async def test_an_outage_of_the_permission_service_is_not_an_empty_draft(
    env: CourseEnv, monkeypatch
) -> None:
    path_id = await create_course(env)
    with monkeypatch.context() as outage:
        lose_connection(outage)
        with pytest.raises(AccessError) as busy:
            await env.api.get(f"/api/mastery-paths/topics/{path_id}/draft")
        assert busy.value.status_code == 503
        # The outline is saved, and the materials follow when the service is back.
        await build(path_id)
    assert not any(s.source_id == "la" for s in LearningStore().get_topic(path_id).sources)

    draft = CourseDraft.build_draft(LearningStore(), path_id)

    assert {"la", "la2"} <= {s["source_id"] for s in draft["attached"]}


@pytest.mark.asyncio
async def test_wizard_book_can_be_removed_and_goal_cannot(env: CourseEnv) -> None:
    path_id = await create_course(
        env,
        sources=[
            {"kind": "goal", "label": "Learning goal", "excerpt": "x"},
            {"kind": "book", "source_id": "bk-a", "label": "Book A"},
        ],
    )
    draft = CourseDraft.build_draft(LearningStore(), path_id)
    book = next(a for a in draft["attached"] if a["source_id"] == "bk-a")
    assert book["candidate_id"] is None and book["available"] is False
    goal = next(s for s in LearningStore().get_topic(path_id).sources if s.kind.value == "goal")
    refused = await env.api.delete(f"/api/mastery-paths/topics/{path_id}/draft/sources/{goal.id}")
    assert refused.status_code == 400
    missing = await env.api.delete(f"/api/mastery-paths/topics/{path_id}/draft/sources/nope")
    assert missing.status_code == 404
    removed = await env.api.delete(
        f"/api/mastery-paths/topics/{path_id}/draft/sources/{book['id']}"
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["course"]["books"] == []
    sources = LearningStore().get_topic(path_id).sources
    assert any(source.id == goal.id for source in sources)
    assert all(source.id != book["id"] for source in sources)
