# MIT-licensed project file (not derived from DeepTutor sources).
"""What the first build attaches, and what a withdrawn library leaves behind."""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.access.entry import Busy
from deeptutor.capabilities.mastery.tools import MasteryBuildTool
from deeptutor.core.errors import AccessError
from deeptutor.evidence import catalog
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
    refusing,
    shelve,
    status_of,
    tool_kwargs,
)
from tests.casdoor_fake import lose_connection

#: Where the materials of a course are stored.
SOURCES = "mastery_topic_sources"


@pytest.mark.asyncio
async def test_course_api_keeps_distinct_ids_and_rejects_legacy_paths(env: CourseEnv):
    books = [
        {"kb_name": kb, "document_id": identity, "unresolved": False}
        for kb, identity in (("admin:kb:a", "doc-a"), ("user:kb:a", "doc-b"))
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
    assert response.status_code == 422, response.text
    response = await env.api.get("/api/courses")
    listed = {course["canonical_name"]: course["books"] for course in response.json()["courses"]}
    assert listed["Synthetic references"] == [
        {**book, "available": False, "unavailable_reason": "revoked"} for book in books
    ]
    assert "Legacy references" not in listed


@pytest.mark.asyncio
async def test_first_build_attaches_defaults_and_confirm_changes_only_the_status(
    env: CourseEnv,
) -> None:
    """Defaults attach at the first build; confirm leaves sources and books alone."""
    path_id = await create_course(
        env,
        sources=[
            {"kind": "goal", "label": "Learning goal", "excerpt": "掌握线性代数的特征值"},
            {"kind": "file", "source_id": "bk-a", "label": "Book A"},
        ],
    )
    created = CourseDraft.build_draft(LearningStore(), path_id)["course"]
    assert created["books"] == [
        {
            "kb_name": None,
            "document_id": "bk-a",
            "unresolved": True,
            "available": False,
            "unavailable_reason": "unresolved",
        }
    ], "creation attaches nothing beyond the wizard's sources"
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
    assert ("file", env.shelf["math_tb"].document_id("la")) in attached and (
        "file",
        env.shelf["math_tb2"].document_id("la2"),
    ) in attached
    assert ("file", env.shelf["mine"].document_id("u1")) not in attached, (
        "uploads stay unchecked unless the learner checks them"
    )
    assert {book["document_id"] for book in course["books"]} >= {
        "bk-a",
        env.shelf["math_tb"].document_id("la"),
        env.shelf["math_tb2"].document_id("la2"),
    }

    await build(path_id, [chapter("M2", "行列式")])
    toggled = next(
        c
        for g in CourseDraft.build_draft(LearningStore(), path_id)["groups"]
        for c in g["candidates"]
        if c["source_id"] == env.shelf["math_tb2"].document_id("la2")
    )
    off = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{toggled['id']}",
        json={"checked": False},
    )
    assert off.status_code == 200, off.text
    await build(path_id, [chapter("M3", "矩阵的秩")])
    before_topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()["sources"]
    before_books = CourseDraft.build_draft(LearningStore(), path_id)["course"]["books"]
    assert env.shelf["math_tb2"].document_id("la2") not in {
        book["document_id"] for book in before_books
    }, "a later build must not re-attach what the learner unchecked"

    response = await env.api.post(f"/api/courses/{course['course_id']}/confirm")
    assert response.status_code == 200, response.text
    assert response.json()["course"]["path_status"] == "final"
    assert response.json()["course"]["books"] == [
        {
            key: value
            for key, value in book.items()
            if key in {"kb_name", "document_id", "unresolved"}
        }
        for book in before_books
    ]
    after_topic = (await env.api.get(f"/api/mastery-paths/topics/{path_id}")).json()["sources"]
    assert [s["id"] for s in after_topic] == [s["id"] for s in before_topic]


@pytest.mark.asyncio
async def test_after_the_first_build_checked_means_attached(env: CourseEnv) -> None:
    path_id = await create_course(env)
    before = candidates_of(path_id)
    assert (
        before[env.shelf["math_tb"].document_id("la")]["checked"]
        and not before[env.shelf["math_tb"].document_id("la")]["attached"]
    )
    await build(path_id)
    after = candidates_of(path_id)
    assert (
        after[env.shelf["math_tb"].document_id("la")]["checked"]
        and after[env.shelf["math_tb"].document_id("la")]["attached"]
    )
    # Detach behind the card's back: a default must not reappear as checked.
    source = next(
        s
        for s in LearningStore().get_topic(path_id).sources
        if s.source_id == env.shelf["math_tb"].document_id("la")
    )
    response = await env.api.delete(
        f"/api/mastery-paths/topics/{path_id}/draft/sources/{source.id}"
    )
    assert response.status_code == 200, response.text
    assert candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]["checked"] is False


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
    assert (
        attached
        == before
        == {env.shelf["math_tb"].document_id("la"), env.shelf["math_tb2"].document_id("la2")}
    )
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
    assert not any(
        s.source_id == env.shelf["math_tb"].document_id("la")
        for s in LearningStore().get_topic(path_id).sources
    )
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
    assert (
        before[env.shelf["math_tb"].document_id("la")]["checked"] is True
        and before[env.shelf["math_tb"].document_id("la")]["attached"] is False
    )
    await build(path_id)
    after = {
        i["source"]["source_id"]: i
        for i in (await status_of(path_id))["material_candidates"]["items"]
    }
    assert after[env.shelf["math_tb"].document_id("la")]["attached"] is True
    assert (
        "attached=true is the only proof" in (await status_of(path_id))["material_candidates_note"]
    )


@pytest.mark.asyncio
async def test_a_failed_first_attach_is_retried(env: CourseEnv) -> None:
    path_id = await create_course(env)
    with refusing(SOURCES):
        await build(path_id)
    assert [s.kind.value for s in LearningStore().get_topic(path_id).sources] == ["goal"]

    draft = CourseDraft.build_draft(
        LearningStore(), path_id
    )  # the draft GET retries while designing

    attached = {(a["kind"], a["source_id"]) for a in draft["attached"]}
    assert ("file", env.shelf["math_tb"].document_id("la")) in attached


@pytest.mark.asyncio
async def test_retry_attaches_remaining_defaults_after_a_learner_toggle(env: CourseEnv) -> None:
    """Learner choices do not block the retry; they still decide what attaches."""
    path_id = await create_course(env)
    la2 = candidates_of(path_id)[env.shelf["math_tb2"].document_id("la2")]
    off = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{la2['id']}", json={"checked": False}
    )
    assert off.status_code == 200, off.text
    with refusing(SOURCES):
        await build(path_id)

    draft = CourseDraft.build_draft(LearningStore(), path_id)

    attached = {a["source_id"] for a in draft["attached"]}
    assert env.shelf["math_tb"].document_id("la") in attached, (
        "the remaining default attaches on retry"
    )
    assert env.shelf["math_tb2"].document_id("la2") not in attached, (
        "the learner's uncheck still applies"
    )
    assert CourseDraft._attempts(LearningStore(), path_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failures,attached", [(2, {"la", "la2"}), (3, set())])
async def test_retries_stop_after_three_attempts(
    env: CourseEnv, failures: int, attached: set[str]
) -> None:
    path_id = await create_course(env)
    with refusing(SOURCES):
        await build(path_id)  # the first attempt
        for _ in range(failures - 1):
            assert CourseDraft.build_draft(LearningStore(), path_id)["attached"] == []

    draft = CourseDraft.build_draft(LearningStore(), path_id)

    assert {s["source_id"] for s in draft["attached"]} == {env.document_id(key) for key in attached}
    assert CourseDraft._attempts(LearningStore(), path_id) is None


@pytest.mark.asyncio
async def test_build_draft_retry_pending_attach_handles_long_candidate_title(
    env: CourseEnv,
) -> None:
    long_title = "Long Textbook Title " * 20
    assert len(long_title) > SOURCE_LABEL_MAX_CHARS
    library = shelve(
        env.libraries,
        "long_tb",
        {"long-title.pdf": ("book", long_title, "math")},
        purpose="textbook",
    )
    path_id = await create_course(env)
    store = LearningStore()
    with refusing(SOURCES):
        await build(path_id)

    payload = CourseDraft.build_draft(store, path_id)

    assert CourseDraft._attempts(store, path_id) is None
    [attached] = [
        s for s in payload["attached"] if s["source_id"] == library.document_id("long-title.pdf")
    ]
    assert attached["label"] == long_title[:SOURCE_LABEL_MAX_CHARS].strip()
    topic = store.get_topic(path_id)
    assert any(s.source_id == library.document_id("long-title.pdf") for s in topic.sources)


@pytest.mark.asyncio
async def test_a_library_revoked_before_the_build_is_not_attached(env: CourseEnv) -> None:
    path_id = await create_course(env)
    assert candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]["checked"]
    env.libraries.revoke(STUDENT, env.shelf["math_tb"].ref)

    await build(path_id)

    attached = {s.source_id for s in LearningStore().get_topic(path_id).sources}
    assert (
        env.shelf["math_tb"].document_id("la") not in attached
        and env.shelf["math_tb2"].document_id("la2") in attached
    )


@pytest.mark.asyncio
async def test_a_revoked_library_leaves_the_draft_working(env: CourseEnv) -> None:
    path_id = await create_course(env)
    await build(path_id)
    la = candidates_of(path_id)[env.shelf["math_tb"].document_id("la")]
    assert la["attached"]

    env.libraries.revoke(STUDENT, env.shelf["math_tb"].ref)

    response = await env.api.get(f"/api/mastery-paths/topics/{path_id}/draft")
    assert response.status_code == 200, response.text
    draft = response.json()
    offered = {c["source_id"] for g in draft["groups"] for c in g["candidates"]}
    assert (
        env.shelf["math_tb"].document_id("la") not in offered
        and env.shelf["math_tb2"].document_id("la2") in offered
    )
    listed = (await status_of(path_id))["material_candidates"]["items"]
    assert "admin:kb:math_tb" not in {item["kb_name"] for item in listed}
    # The outline and the note of what was attached stay; it is no candidate any more.
    assert [m["name"] for m in draft["outline"]] == ["M"]
    [kept] = [
        s for s in draft["attached"] if s["source_id"] == env.shelf["math_tb"].document_id("la")
    ]
    assert (kept["candidate_id"], kept["kb_name"]) == (None, "math_tb")
    toggled = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{la['id']}", json={"checked": True}
    )
    assert toggled.status_code == 404, toggled.text
    picked = await add_book(
        env,
        path_id,
        kb_id="admin:kb:math_tb",
        document_id=env.shelf["math_tb"].document_id("la"),
        title="Again",
    )
    assert picked.status_code == 404, picked.text
    # It can still be taken off.
    removed = await env.api.delete(
        f"/api/mastery-paths/topics/{path_id}/draft/sources/{kept['id']}"
    )
    assert removed.status_code == 200, removed.text
    assert env.shelf["math_tb"].document_id("la") not in {
        s["source_id"] for s in removed.json()["attached"]
    }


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
    assert not any(
        s.source_id == env.shelf["math_tb"].document_id("la")
        for s in LearningStore().get_topic(path_id).sources
    )

    draft = CourseDraft.build_draft(LearningStore(), path_id)

    assert {env.shelf["math_tb"].document_id("la"), env.shelf["math_tb2"].document_id("la2")} <= {
        s["source_id"] for s in draft["attached"]
    }


@pytest.mark.asyncio
async def test_mastery_status_reports_materials_unavailable_during_permission_outage(
    env: CourseEnv, monkeypatch
) -> None:
    path_id = await create_course(env)
    with monkeypatch.context() as outage:
        lose_connection(outage)
        status = await status_of(path_id)

    assert status["material_candidates"]["notice"] == (
        "Materials are temporarily unavailable; please try again later."
    )
    assert "items" not in status["material_candidates"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "notice"),
    [
        (
            Busy("No permission decision"),
            "Materials are temporarily unavailable; please try again later.",
        ),
        (
            AccessError(503, "No permission decision"),
            "Materials are temporarily unavailable; please try again later.",
        ),
        (AccessError(403, "Library access denied"), "The materials list could not be read."),
        (AccessError(404, "Library not found"), "The materials list could not be read."),
    ],
    ids=["busy", "503", "403", "404"],
)
async def test_mastery_status_distinguishes_access_errors(
    env: CourseEnv, monkeypatch, failure: Exception, notice: str
) -> None:
    path_id = await create_course(env)

    def unavailable_catalog():
        raise failure

    monkeypatch.setattr(catalog, "list_libraries", unavailable_catalog)

    status = await status_of(path_id)

    assert status["material_candidates"] == {"notice": notice}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [Busy("No permission decision"), AccessError(503, "No permission decision")],
    ids=["busy", "503"],
)
async def test_document_attach_survives_a_candidate_lookup_outage(
    env: CourseEnv, monkeypatch, caplog, failure: Exception
) -> None:
    path_id = await create_course(env)
    list_libraries = catalog.list_libraries
    failed = False

    def interrupted_catalog():
        nonlocal failed
        if not failed:
            failed = True
            raise failure
        return list_libraries()

    monkeypatch.setattr(catalog, "list_libraries", interrupted_catalog)

    response = await add_book(
        env,
        path_id,
        kb_id=env.shelf["mine"].ref,
        document_id=env.shelf["mine"].document_id("u1"),
        title="My notes",
    )

    assert response.status_code == 200, response.text
    assert [s["source_id"] for s in response.json()["attached"]] == [
        env.shelf["mine"].document_id("u1")
    ]
    sources = [
        s
        for s in LearningStore().get_topic(path_id).sources
        if s.source_id == env.shelf["mine"].document_id("u1")
    ]
    assert len(sources) == 1
    assert response.json()["course"]["books"] == [
        {
            "kb_name": "user:kb:mine",
            "document_id": env.shelf["mine"].document_id("u1"),
            "unresolved": False,
            "available": True,
            "unavailable_reason": None,
        }
    ]
    assert "adding the book without candidate lookup" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [403, 404])
async def test_document_attach_propagates_a_candidate_lookup_access_error(
    env: CourseEnv, monkeypatch, status_code: int
) -> None:
    path_id = await create_course(env)

    def unavailable_catalog():
        raise AccessError(status_code, "Library access failed")

    monkeypatch.setattr(catalog, "list_libraries", unavailable_catalog)

    with pytest.raises(AccessError, match="Library access failed") as error:
        await add_book(
            env,
            path_id,
            kb_id=env.shelf["mine"].ref,
            document_id=env.shelf["mine"].document_id("u1"),
            title="My notes",
        )

    assert error.value.status_code == status_code
    assert env.shelf["mine"].document_id("u1") not in {
        s.source_id for s in LearningStore().get_topic(path_id).sources
    }


@pytest.mark.asyncio
async def test_document_attach_reports_a_permission_outage_without_writing(
    env: CourseEnv, monkeypatch
) -> None:
    path_id = await create_course(env)
    with monkeypatch.context() as outage:
        lose_connection(outage)
        unavailable = await add_book(
            env,
            path_id,
            kb_id=env.shelf["mine"].ref,
            document_id=env.shelf["mine"].document_id("u1"),
            title="My notes",
        )
    assert unavailable.status_code == 503, unavailable.text
    assert env.shelf["mine"].document_id("u1") not in {
        source.source_id for source in LearningStore().get_topic(path_id).sources
    }

    response = await add_book(
        env,
        path_id,
        kb_id=env.shelf["mine"].ref,
        document_id=env.shelf["mine"].document_id("u1"),
        title="My notes",
    )

    assert response.status_code == 200, response.text
    sources = [
        source
        for source in LearningStore().get_topic(path_id).sources
        if source.source_id == env.shelf["mine"].document_id("u1")
    ]
    assert len(sources) == 1


@pytest.mark.asyncio
async def test_document_attach_propagates_an_unexpected_candidate_lookup_error(
    env: CourseEnv, monkeypatch
) -> None:
    path_id = await create_course(env)
    real_read_text = Path.read_text
    metadata = env.shelf["mine"].folder / "doc_meta.json"
    failed = False

    def broken_read(path, *args, **kwargs):
        nonlocal failed
        if path == metadata and not failed:
            failed = True
            raise RuntimeError("synthetic candidate lookup failure")
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", broken_read)
    with pytest.raises(RuntimeError, match="synthetic candidate lookup failure"):
        await add_book(
            env,
            path_id,
            kb_id=env.shelf["mine"].ref,
            document_id=env.shelf["mine"].document_id("u1"),
            title="My notes",
        )
    assert env.shelf["mine"].document_id("u1") not in {
        source.source_id for source in LearningStore().get_topic(path_id).sources
    }


@pytest.mark.asyncio
async def test_mastery_status_reports_a_catalog_failure_without_claiming_an_outage(
    env: CourseEnv, monkeypatch
) -> None:
    path_id = await create_course(env)

    real_read_text = Path.read_text
    metadata = env.shelf["mine"].folder / "doc_meta.json"

    def broken_read(path, *args, **kwargs):
        if path == metadata:
            raise RuntimeError("synthetic catalog failure")
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", broken_read)
    status = await status_of(path_id)

    assert status["material_candidates"] == {
        "notice": "The materials list could not be read.",
    }


@pytest.mark.asyncio
async def test_wizard_book_can_be_removed_and_goal_cannot(env: CourseEnv) -> None:
    path_id = await create_course(
        env,
        sources=[
            {"kind": "goal", "label": "Learning goal", "excerpt": "x"},
            {"kind": "file", "source_id": "bk-a", "label": "Book A"},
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
