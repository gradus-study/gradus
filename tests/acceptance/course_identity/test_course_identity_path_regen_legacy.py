"""Regeneration, book references and legacy upgrade.

Interface assumptions beyond harness.py A1-A12:
  R1  Regeneration (case 12): TurnRuntimeManager.regenerate_last_turn(session_id) returns (session, turn). The old
      turn record becomes status 'superseded' with superseded_by_turn_id set to the new turn. The new record keeps
      the binding. The binding's origin_turn_id is moved, so the proposal is re-issued once on the new message with
      the same proposal_id and the same status. superseded_turn_id is on the context metadata and on the
      tm wire. A pending conversation does not re-match at all (exact JEV call count is unchanged).
      A bound regeneration may run the shift check, so the gate only asserts that no matching proposal is created.
  R2  Book references (case 13): identity.resolve_mastery_path_binding(book_references=[...], session_id=...) no
      longer returns the first book's id. A turn that carries
      book_references and no course gets path_id '' and creates no mastery path named after the book.
      The migration marker tm_course_bookref_pin_v1 is recorded once in mastery_schema_migrations.
  R3  Legacy upgrade (case 14): a teaching path with owner_session_id '' and a knowledge-point module is adopted with
      POST /api/courses {adopt_path_id}. The adopted path keeps its path_id, the course origin is legacy_upgrade, and
      the member conversations are bound with source legacy_upgrade and confirmed true. A second adoption is 409
      path_already_linked. scripts/course_upgrade.py --dry-run writes nothing; the gate
      runs it in-process with runpy and the same storage patch as the harness (its CLI root flag is not fixed).
      A session with no teaching path and no binding row gets first-turn matching on its next tm turn.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import runpy
import sys

import pytest

from tests.acceptance.course_identity.harness import (
    DT_ROOT,
    CourseEnv,
    error_code,
    proposals_of,
    rows,
    tm_wire_body,
)

pytestmark = pytest.mark.asyncio


def _seed_legacy_path(path_id: str, session_id: str) -> None:
    """A teaching path from before courses: one module with one knowledge point, owner '', one member conversation."""
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
        LearningProgress,
    )
    from deeptutor.learning.storage import LearningStore

    store = LearningStore()
    progress = LearningProgress(book_id=path_id)
    progress.modules = [
        LearningModule(
            id="m1",
            name="第一章",
            order=0,
            knowledge_points=[KnowledgePoint(id="kp1", name="向量空间", type=KnowledgeType.MEMORY, module_id="m1")],
        )
    ]
    store.save(progress)
    store.bind_session(path_id, session_id, owns_path=False)


async def test_regeneration_supersedes_and_keeps_the_binding(course_env: CourseEnv, tm_stub, monkeypatch):
    """The replaced turn is voided; the bound course stays and nothing is re-issued."""
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, "线性代数的特征值")
    notice = proposals_of(first.events)
    assert [p["kind"] for p in notice] == ["attach_notice"], notice
    proposal_id = notice[0]["proposal_id"]

    matching_before = len(env.jev.choice_bodies)
    session, regen = await env.turns.runtime.regenerate_last_turn(first.session_id)
    regen_id = regen["id"]
    await env.turns.drain(regen_id)
    result = env.turns.result(first.session_id, regen_id)

    old = env.turn_record(first.turn_id)
    assert old["status"] == "superseded", old
    assert old["superseded_by_turn_id"] == regen_id
    assert env.turn_record(regen_id) is None, "a turn without learning events has no record"
    assert result.course["binding_id"] == old["binding_id"]
    assert result.course["course_id"] == linalg["course_id"]

    assert proposals_of(result.events) == [], "no proposal is re-issued"
    [kept] = [r for r in env.proposal_rows(first.session_id) if r["proposal_id"] == proposal_id]
    assert kept["status"] == notice[0]["status"], "the bound course's notice stays"

    matching_proposals = [r for r in env.proposal_rows(first.session_id) if r["kind"] == "attach_notice"]
    assert len(matching_proposals) == 1, "regeneration must not match again"
    assert len(env.jev.choice_bodies) == matching_before

    assert result.context.metadata.get("superseded_turn_id") == first.turn_id
    body = await tm_wire_body(monkeypatch, tm_stub, result.context)
    assert body["metadata"]["deeptutor"]["superseded_turn_id"] == first.turn_id


async def test_pending_regeneration_matches_again(course_env: CourseEnv):
    """The voided first turn's candidates are withdrawn and the replacement matches."""
    env = course_env
    await env.create_course("线性代数", "math")
    await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.6, "概率论": 0.5}
    first = await env.turns.send(None, "线性代数和概率论")
    proposal_id = proposals_of(first.events)[0]["proposal_id"]
    binding_before = await env.binding(first.session_id)

    jev_before = len(env.jev.bodies)
    _session, regen = await env.turns.runtime.regenerate_last_turn(first.session_id)
    await env.turns.drain(regen["id"])
    result = env.turns.result(first.session_id, regen["id"])

    assert len(env.jev.bodies) > jev_before, "the replacement is a first turn again"
    binding_after = await env.binding(first.session_id)
    assert binding_after["binding_id"] != binding_before["binding_id"]
    assert binding_after["state"] == "pending" and binding_after["origin_turn_id"] == regen["id"]
    [fresh] = proposals_of(result.events)
    assert fresh["proposal_id"] != proposal_id and fresh["turn_id"] == regen["id"]
    statuses = {r["proposal_id"]: r["status"] for r in env.proposal_rows(first.session_id)}
    assert statuses[proposal_id] == "superseded"


async def test_book_references_do_not_pick_a_path(course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch):
    from deeptutor.learning.identity import resolve_mastery_path_binding

    binding = resolve_mastery_path_binding(book_references=[{"book_id": "book-1"}], session_id="sess-x")
    assert binding.path_id != "book-1", "the first book must no longer become the path id"
    assert binding.owned_by_session is True

    env = course_env
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.05}
    turn = await env.turns.send(
        None,
        "读一下这本书",
        book_references=[{"book_id": "book-1", "page_ids": ["page-1"]}],
    )
    record = env.turn_record(turn.turn_id)
    assert record is not None and record["path_id"] == "", "a book reference alone must not bind a path"

    from deeptutor.learning.storage import LearningStore

    assert not LearningStore().exists("book-1"), "no mastery path may be named after the book"


async def test_bookref_pin_migration_is_recorded_once(course_env: CourseEnv):
    from deeptutor.learning.storage import LearningStore

    LearningStore()
    LearningStore()
    marks = rows(
        course_env.db_path,
        "SELECT name FROM mastery_schema_migrations WHERE name = ?",
        ("tm_course_bookref_pin_v1",),
    )
    assert len(marks) == 1, "the bookref pin is one-time and idempotent"


async def test_adopt_legacy_path_keeps_its_id(course_env: CourseEnv):
    env = course_env
    _seed_legacy_path("legacy-path", "sess-legacy")

    response = await env.api.post(
        "/api/courses",
        json={"discipline": "math", "canonical_name": "旧教案", "adopt_path_id": "legacy-path"},
    )
    assert response.status_code == 201, response.text
    course = response.json()["course"]
    assert course["path_id"] == "legacy-path", "the path id must not change (evidence and leases key on it)"
    assert course["origin"] == "legacy_upgrade"

    view = await env.session_view("sess-legacy")
    binding = view["binding"]
    assert binding is not None, "member conversations are bound on adoption"
    assert binding["course_id"] == course["course_id"]
    assert binding["source"] == "legacy_upgrade"
    assert binding["confirmed"] in (True, 1)

    again = await env.api.post(
        "/api/courses",
        json={"discipline": "math", "canonical_name": "另一名称", "adopt_path_id": "legacy-path"},
    )
    assert again.status_code == 409, again.text
    assert error_code(again) == "path_already_linked"


async def test_dry_run_upgrade_writes_nothing(course_env: CourseEnv, monkeypatch: pytest.MonkeyPatch):
    env = course_env
    _seed_legacy_path("legacy-path", "sess-legacy")
    before_courses = rows(env.db_path, "SELECT COUNT(*) AS n FROM tm_courses")[0]["n"]
    before_paths = rows(env.db_path, "SELECT path_id, owner_session_id, revision FROM mastery_paths ORDER BY path_id")

    script = DT_ROOT / "scripts" / "course_upgrade.py"
    assert script.exists(), "scripts/course_upgrade.py is missing"
    monkeypatch.setattr(sys, "argv", [str(script), "--dry-run"])
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        assert exc.code in (0, None), f"dry run exited with {exc.code}"

    assert rows(env.db_path, "SELECT COUNT(*) AS n FROM tm_courses")[0]["n"] == before_courses
    assert rows(env.db_path, "SELECT path_id, owner_session_id, revision FROM mastery_paths ORDER BY path_id") == before_paths
    assert rows(env.db_path, "SELECT COUNT(*) AS n FROM tm_session_courses")[0]["n"] == 0


async def test_session_without_teaching_path_matches_on_its_next_tm_turn(course_env: CourseEnv):
    env = course_env
    await env.create_course("线性代数", "math")
    plain = await env.turns.send(None, "旧对话里的一个普通问题", capability="chat", workspace_mode="")
    assert env.binding_rows(plain.session_id) == [], "a plain conversation has no binding row"

    env.jev.probs = {"线性代数": 0.95}
    second = await env.turns.send(plain.session_id, "线性代数的特征值")
    binding = await env.binding(plain.session_id)
    assert binding is not None and binding["state"] == "bound", "the first tm turn runs first-turn matching"
    assert binding["source"] in ("jev_auto", "literal")
    assert env.turn_record(second.turn_id)["course_id"] == binding["course_id"]
