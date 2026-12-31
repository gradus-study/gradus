# MIT-licensed project file (not derived from DeepTutor sources).
"""Books that a student picks in a library, beside the candidates."""

from __future__ import annotations

import pytest

from deeptutor.learning.course_draft import (
    CourseDraft,
    SourceRules,
)
from deeptutor.learning.storage import LearningStore
from tests.api.course_draft.conftest import (
    STUDENT,
    CourseEnv,
    add_book,
    call_sources,
    candidates_of,
    create_course,
    shelve,
    status_of,
)


@pytest.mark.asyncio
async def test_add_draft_source_attaches_catalog_book_without_bib_metadata(env: CourseEnv) -> None:
    env.shelf["phys_tb"].add({"qm.pdf": b"%PDF"})
    path_id = await create_course(env)
    assert candidates_of(path_id)[env.shelf["phys_tb"].document_id("qm.pdf")]["title"] == "qm.pdf"

    resp = await add_book(
        env,
        path_id,
        kb_id="admin:kb:phys_tb",
        document_id=env.shelf["phys_tb"].document_id("qm.pdf"),
        title="Quantum Mechanics",
    )

    assert resp.status_code == 200, resp.text
    attached = resp.json()["attached"]
    assert any(
        s["kind"] == "file"
        and s["source_id"] == env.shelf["phys_tb"].document_id("qm.pdf")
        and s["label"] == "Quantum Mechanics"
        for s in attached
    )
    stored = LearningStore().get_topic(path_id).sources
    assert any(
        s.kind.value == "file"
        and s.source_id == env.shelf["phys_tb"].document_id("qm.pdf")
        and s.metadata.get("kb_name") == "admin:kb:phys_tb"
        for s in stored
    )


@pytest.mark.asyncio
async def test_add_draft_source_hides_unreadable_documents(env: CourseEnv) -> None:
    secret = shelve(
        env.libraries,
        "secret_tb",
        {"sec": ("book", "Secret Book", "physics")},
        readers=(),
        purpose="textbook",
        source="admin",
    )
    secret.add({"secret.pdf": b"%PDF"})
    path_id = await create_course(env)
    book = {
        "kb_id": secret.ref,
        "document_id": secret.document_id("secret.pdf"),
        "title": "Secret Book",
    }

    assert (await add_book(env, path_id, **book)).status_code == 404
    env.libraries.grant(STUDENT, secret.ref)
    assert (await add_book(env, path_id, **book)).status_code == 200


@pytest.mark.asyncio
async def test_add_draft_source_returns_404_for_unknown_document(env: CourseEnv) -> None:
    path_id = await create_course(env)

    resp = await add_book(
        env, path_id, kb_id="admin:kb:math_tb", document_id="missing.pdf", title="Missing"
    )

    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_add_draft_source_is_idempotent(env: CourseEnv) -> None:
    env.shelf["phys_tb"].add({"qm.pdf": b"%PDF"})
    path_id = await create_course(env)
    book = {
        "kb_id": "admin:kb:phys_tb",
        "document_id": env.shelf["phys_tb"].document_id("qm.pdf"),
        "title": "Quantum Mechanics",
    }

    first = await add_book(env, path_id, **book)
    second = await add_book(env, path_id, **book)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    matches = [
        s
        for s in second.json()["attached"]
        if s["source_id"] == env.shelf["phys_tb"].document_id("qm.pdf")
    ]
    assert len(matches) == 1
    assert matches[0]["kb_id"] == "admin:kb:phys_tb"
    assert matches[0]["kb_name"] == "phys_tb"
    stored = [
        s
        for s in LearningStore().get_topic(path_id).sources
        if s.source_id == env.shelf["phys_tb"].document_id("qm.pdf")
    ]
    assert len(stored) == 1


@pytest.mark.asyncio
async def test_add_draft_source_returns_404_for_unknown_path_id(env: CourseEnv) -> None:
    env.shelf["phys_tb"].add({"qm.pdf": b"%PDF"})

    resp = await add_book(
        env,
        "nonexistent-path",
        kb_id="admin:kb:phys_tb",
        document_id=env.shelf["phys_tb"].document_id("qm.pdf"),
        title="Quantum Mechanics",
    )

    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "Mastery topic not found"


@pytest.mark.asyncio
async def test_add_draft_source_rejects_path_traversal_document_key(env: CourseEnv) -> None:
    library = env.shelf["phys_tb"]
    (library.base / "secret.pdf").write_bytes(b"%PDF")
    assert (library.raw / "../../secret.pdf").is_file()
    path_id = await create_course(env)

    resp = await add_book(
        env, path_id, kb_id=library.ref, document_id="../../secret.pdf", title="Secret"
    )

    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_add_draft_source_rejects_overlong_fields(env: CourseEnv) -> None:
    env.shelf["phys_tb"].add({"qm.pdf": b"%PDF"})
    path_id = await create_course(env)
    kb = "admin:kb:phys_tb"

    long_key = await add_book(env, path_id, kb_id=kb, document_id="a" * 301, title="Too long")
    long_kb = await add_book(
        env,
        path_id,
        kb_id="k" * 201,
        document_id=env.shelf["phys_tb"].document_id("qm.pdf"),
        title="Too long",
    )
    long_title = await add_book(
        env,
        path_id,
        kb_id=kb,
        document_id=env.shelf["phys_tb"].document_id("qm.pdf"),
        title="t" * 201,
    )

    assert long_key.status_code == 422, long_key.text
    assert long_kb.status_code == 422, long_kb.text
    assert long_title.status_code == 422, long_title.text


@pytest.mark.asyncio
async def test_add_draft_source_dedupes_legacy_and_prefixed_kb_both_ways(env: CourseEnv) -> None:
    env.shelf["phys_tb"].add({"qm.pdf": b"%PDF"})
    picked = {
        "kb_id": "admin:kb:phys_tb",
        "document_id": env.shelf["phys_tb"].document_id("qm.pdf"),
        "title": "Quantum Mechanics",
    }
    legacy = {
        "kind": "file",
        "source_id": env.shelf["phys_tb"].document_id("qm.pdf"),
        "label": "Quantum Mechanics",
        "metadata": {"kb_name": "phys_tb", "path": "qm.pdf"},
    }
    store = LearningStore()

    assert SourceRules.identity(
        "file", env.shelf["phys_tb"].document_id("qm.pdf"), "phys_tb"
    ) == SourceRules.identity(
        "file", env.shelf["phys_tb"].document_id("qm.pdf"), "admin:kb:phys_tb"
    )
    assert SourceRules.identity(
        "file", env.shelf["phys_tb"].document_id("qm.pdf"), "admin:kb:phys_tb"
    ) == SourceRules.identity("file", env.shelf["phys_tb"].document_id("qm.pdf"), "user:kb:phys_tb")

    # A record of the time before prefixes comes first.
    legacy_first = await create_course(env)
    CourseDraft.apply_source_changes(store, legacy_first, add=[legacy], candidates=[])
    resp = await add_book(env, legacy_first, **picked)
    assert resp.status_code == 200, resp.text
    assert (
        len(
            [
                s
                for s in resp.json()["attached"]
                if s["source_id"] == env.shelf["phys_tb"].document_id("qm.pdf")
            ]
        )
        == 1
    )
    assert (
        len(
            [
                s
                for s in store.get_topic(legacy_first).sources
                if s.source_id == env.shelf["phys_tb"].document_id("qm.pdf")
            ]
        )
        == 1
    )

    # The other way round.
    prefixed_first = await create_course(
        env, course={"discipline": "math", "canonical_name": "数学分析"}
    )
    resp = await add_book(env, prefixed_first, **picked)
    assert resp.status_code == 200, resp.text
    result = CourseDraft.apply_source_changes(store, prefixed_first, add=[legacy], candidates=[])
    assert result["added"] == []
    assert result["unchanged"] == [env.shelf["phys_tb"].document_id("qm.pdf")]
    assert (
        len(
            [
                s
                for s in store.get_topic(prefixed_first).sources
                if s.source_id == env.shelf["phys_tb"].document_id("qm.pdf")
            ]
        )
        == 1
    )


@pytest.mark.asyncio
async def test_add_draft_source_rejects_kb_name_only_payload(env: CourseEnv) -> None:
    env.shelf["phys_tb"].add({"qm.pdf": b"%PDF"})
    path_id = await create_course(env)

    resp = await add_book(
        env,
        path_id,
        kb_name="phys_tb",
        document_id=env.shelf["phys_tb"].document_id("qm.pdf"),
        title="Quantum Mechanics",
    )

    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_add_draft_source_disambiguates_same_name_user_and_admin_libraries(
    env: CourseEnv,
) -> None:
    shared = shelve(
        env.libraries,
        "shared_clash",
        {"adm": ("book", "Admin Shared Book", "physics")},
        purpose="textbook",
        source="admin",
    )
    own = shelve(
        env.libraries,
        "shared_clash",
        {"stu": ("note", "Student Shared Note", "")},
        owner=STUDENT,
        source="user",
    )
    shared.add({"admin_only.pdf": b"%PDF-admin"})
    own.add({"student_only.pdf": b"%PDF-student"})
    path_id = await create_course(env)

    admin_hit = await add_book(
        env,
        path_id,
        kb_id="admin:kb:shared_clash",
        document_id=shared.document_id("admin_only.pdf"),
        title="Admin Shared Book",
    )
    user_hit = await add_book(
        env,
        path_id,
        kb_id="user:kb:shared_clash",
        document_id=own.document_id("student_only.pdf"),
        title="Student Shared Note",
    )
    admin_miss = await add_book(
        env,
        path_id,
        kb_id="admin:kb:shared_clash",
        document_id=own.document_id("student_only.pdf"),
        title="Wrong",
    )
    user_miss = await add_book(
        env,
        path_id,
        kb_id="user:kb:shared_clash",
        document_id=shared.document_id("admin_only.pdf"),
        title="Wrong",
    )

    assert admin_hit.status_code == 200, admin_hit.text
    assert any(
        s["source_id"] == shared.document_id("admin_only.pdf")
        and s["kb_id"] == "admin:kb:shared_clash"
        and s["kb_name"] == "shared_clash"
        for s in admin_hit.json()["attached"]
    )
    assert user_hit.status_code == 200, user_hit.text
    assert any(
        s["source_id"] == own.document_id("student_only.pdf")
        and s["kb_id"] == "user:kb:shared_clash"
        and s["kb_name"] == "shared_clash"
        for s in user_hit.json()["attached"]
    ), user_hit.json()["attached"]
    assert admin_miss.status_code == 404, admin_miss.text
    assert user_miss.status_code == 404, user_miss.text


@pytest.mark.asyncio
async def test_add_draft_source_allows_same_document_key_across_same_name_libraries(
    env: CourseEnv,
) -> None:
    shared = shelve(
        env.libraries,
        "shared_clash",
        {"adm": ("book", "Admin Shared Book", "physics")},
        purpose="textbook",
        source="admin",
    )
    own = shelve(
        env.libraries,
        "shared_clash",
        {"stu": ("note", "Student Shared Note", "")},
        owner=STUDENT,
        source="user",
    )
    shared.add({"shared.pdf": b"%PDF-admin"})
    own.add({"shared.pdf": b"%PDF-student"})
    path_id = await create_course(env)

    admin_hit = await add_book(
        env,
        path_id,
        kb_id="admin:kb:shared_clash",
        document_id=shared.document_id("shared.pdf"),
        title="Admin Shared Book",
    )
    user_hit = await add_book(
        env,
        path_id,
        kb_id="user:kb:shared_clash",
        document_id=own.document_id("shared.pdf"),
        title="Student Shared Note",
    )

    assert admin_hit.status_code == 200, admin_hit.text
    assert user_hit.status_code == 200, user_hit.text
    attached = [
        (s["kb_id"], s["label"])
        for s in user_hit.json()["attached"]
        if s["source_id"] in {shared.document_id("shared.pdf"), own.document_id("shared.pdf")}
    ]
    assert sorted(attached) == [
        ("admin:kb:shared_clash", "Admin Shared Book"),
        ("user:kb:shared_clash", "Student Shared Note"),
    ]


@pytest.mark.asyncio
async def test_add_draft_source_allows_readonly_admin_kb_and_isolates_other_user(
    env: CourseEnv, as_user
) -> None:
    env.shelf["phys_tb"].add({"qm.pdf": b"%PDF"})
    with as_user("student-2", role="user"):
        private = shelve(
            env.libraries,
            "priv_notes",
            {"p1": ("note", "Private Note", "")},
            owner="student-2",
            source="user",
        )
    private.add({"secret.pdf": b"%PDF-secret"})
    env.libraries.grant("student-2", env.shelf["phys_tb"].ref)
    path_id = await create_course(env)
    book = {
        "kb_id": "admin:kb:phys_tb",
        "document_id": env.shelf["phys_tb"].document_id("qm.pdf"),
        "title": "Quantum",
    }

    # A library of the site is read-only for a student, and still a source of books.
    ok = await add_book(env, path_id, **book)
    # The library of another student is not.
    forbidden_kb = await add_book(
        env, path_id, kb_id="user:kb:priv_notes", document_id="secret.pdf", title="Secret"
    )
    with as_user("student-2", role="user"):
        cross_path = await add_book(env, path_id, **book)
        its_own = await add_book(env, await create_course(env), **book)

    assert ok.status_code == 200, ok.text
    assert forbidden_kb.status_code == 404, forbidden_kb.text
    assert cross_path.status_code == 404, cross_path.text
    assert its_own.status_code == 200, its_own.text


@pytest.mark.asyncio
async def test_a_picked_book_of_an_own_library_is_its_candidate(env: CourseEnv) -> None:
    path_id = await create_course(env)
    picked = await add_book(
        env,
        path_id,
        kb_id=env.shelf["mine"].ref,
        document_id=env.shelf["mine"].document_id("u1"),
        title="My notes",
    )
    assert picked.status_code == 200, picked.text

    candidate = candidates_of(path_id)[env.shelf["mine"].document_id("u1")]
    toggled = await env.api.put(
        f"/api/mastery-paths/topics/{path_id}/draft/candidates/{candidate['id']}",
        json={"checked": True},
    )

    assert toggled.status_code == 200, toggled.text
    copies = [
        s
        for s in toggled.json()["attached"]
        if s["source_id"] == env.shelf["mine"].document_id("u1")
    ]
    if (candidate["attached"], len(copies)) != (True, 1):
        pytest.fail(f"attached={candidate['attached']} copies={len(copies)}")


@pytest.mark.asyncio
async def test_a_legacy_own_library_pick_stays_attached_without_rewriting(env: CourseEnv) -> None:
    path_id = await create_course(env)
    store = LearningStore()
    CourseDraft.apply_source_changes(
        store,
        path_id,
        add=[
            {
                "kind": "file",
                "source_id": env.shelf["mine"].document_id("u1"),
                "label": "My notes",
                "metadata": {
                    "kb_name": "account:student-1:kb:mine",
                    "path": "u1",
                },
            }
        ],
        candidates=[],
    )

    candidate = candidates_of(path_id)[env.shelf["mine"].document_id("u1")]
    assert candidate["attached"] is True
    assert [
        source.metadata["kb_name"]
        for source in store.get_topic(path_id).sources
        if source.source_id == env.shelf["mine"].document_id("u1")
    ] == ["account:student-1:kb:mine"]


@pytest.mark.asyncio
async def test_mastery_status_candidate_can_be_added_without_a_duplicate(env: CourseEnv) -> None:
    path_id = await create_course(env)
    status = await status_of(path_id)
    candidate = next(
        item
        for item in status["material_candidates"]["items"]
        if item["source"]["source_id"] == env.shelf["mine"].document_id("u1")
    )

    preview, preview_body = await call_sources(
        path_id, action="preview", add=[{"candidate_id": candidate["candidate_id"]}]
    )
    assert preview.success, preview.content
    committed, _ = await call_sources(
        path_id, action="commit", preview_id=preview_body["preview_id"]
    )

    assert committed.success, committed.content
    sources = [
        source
        for source in LearningStore().get_topic(path_id).sources
        if source.source_id == env.shelf["mine"].document_id("u1")
    ]
    assert len(sources) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("document_key", "library_ref"),
    [("u1", "user:kb:mine"), ("la", "admin:kb:math_tb")],
)
async def test_mastery_status_fields_can_be_copied_to_add_a_book_without_a_duplicate(
    env: CourseEnv,
    document_key: str,
    library_ref: str,
) -> None:
    path_id = await create_course(env)
    status = await status_of(path_id)
    item = next(
        item
        for item in status["material_candidates"]["items"]
        if item["source"]["source_id"] == env.document_id(document_key)
    )
    addition = {
        "kind": item["source"]["kind"],
        "source_id": item["source"]["source_id"],
        "label": item["title"],
        "metadata": {"kb_name": item["kb_name"]},
    }

    preview, preview_body = await call_sources(path_id, action="preview", add=[addition])
    assert preview.success, preview.content
    committed, _ = await call_sources(
        path_id, action="commit", preview_id=preview_body["preview_id"]
    )

    assert committed.success, committed.content
    assert item["kb_name"] == library_ref
    preview, preview_body = await call_sources(path_id, action="preview", add=[addition])
    assert preview.success, preview.content
    committed, _ = await call_sources(
        path_id, action="commit", preview_id=preview_body["preview_id"]
    )
    assert committed.success, committed.content
    sources = [
        source
        for source in LearningStore().get_topic(path_id).sources
        if source.source_id == addition["source_id"]
    ]
    assert len(sources) == 1
