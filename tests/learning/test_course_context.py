"""Course context reads and first-turn command replay with synthetic courses."""

import pytest

from deeptutor.learning.course_binding import CourseTurnCoordinator
from deeptutor.learning.course_models import CourseMatch
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.turn_hooks import CourseMatchRequest


def rows(store):
    with store._read() as conn:
        return {
            row[0]: [tuple(value) for value in conn.execute(f'SELECT * FROM "{row[0]}"')]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }


@pytest.mark.asyncio
async def test_bound_context_is_read_only_and_excludes_other_course(tmp_path, monkeypatch):
    store = CourseStore(LearningStore(tmp_path))
    course_a, _, _ = store.create_course(
        canonical_name="Synthetic Algebra", discipline="math", session_id="session-a"
    )
    course_b, _, _ = store.create_course(
        canonical_name="Synthetic Biology", discipline="other", session_id="session-b"
    )
    coordinator = CourseTurnCoordinator()

    async def use_store():
        return store

    monkeypatch.setattr(coordinator, "_store", use_store)
    before = rows(store)
    context = await coordinator.read_context("session-a")
    assert context.block()["course_id"] == course_a.course_id
    assert context.path_id == course_a.path_id
    assert course_b.course_id not in str(context.block())
    assert rows(store) == before
    assert store.books_for_turn("no-event-turn", session_id="session-a") == course_a.books


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["auto", "candidates"])
async def test_matching_replay_writes_nothing(tmp_path, monkeypatch, decision):
    store = CourseStore(LearningStore(tmp_path))
    course, _, _ = store.create_course(canonical_name="Synthetic Algebra", discipline="math")
    coordinator = CourseTurnCoordinator()

    async def use_store():
        return store

    async def match(_message, _courses):
        return CourseMatch(
            decision=decision,
            course_id=course.course_id,
            reason="literal",
            candidates=[{"course_id": course.course_id, "p": 0.6}],
        )

    monkeypatch.setattr(coordinator, "_store", use_store)
    monkeypatch.setattr(coordinator._matcher, "match", match)
    request = CourseMatchRequest(session_id="session-a", turn_id="turn-a", content="Start")
    first = await coordinator.match_course(request)
    assert first.status == ("bound" if decision == "auto" else "pending")
    assert first.proposal.turn_id == request.turn_id
    before = rows(store)
    repeated = await coordinator.match_course(request)
    assert repeated.block() == first.block()
    assert repeated.proposal.proposal_id == first.proposal.proposal_id
    assert rows(store) == before


def _outlined(store, course):
    from deeptutor.learning.models import KnowledgePoint, KnowledgeType, LearningModule

    progress = store.learning_store.load(course.path_id)
    progress.modules = [
        LearningModule(
            id="m1",
            name="Synthetic module",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id="kp1", name="Synthetic point", type=KnowledgeType.CONCEPT, module_id="m1"
                )
            ],
        )
    ]
    store.learning_store.save(progress)
    with store._write() as conn:
        conn.execute(
            "UPDATE tm_courses SET path_status='designing' WHERE course_id=?", (course.course_id,)
        )


async def _context(tmp_path, monkeypatch, *, outline):
    store = CourseStore(LearningStore(tmp_path))
    course, _, _ = store.create_course(
        canonical_name="Synthetic Biochemistry", discipline="other", session_id="session-a"
    )
    if outline:
        _outlined(store, course)
    coordinator = CourseTurnCoordinator()

    async def use_store():
        return store

    monkeypatch.setattr(coordinator, "_store", use_store)
    return store, course, coordinator, await coordinator.read_context("session-a")


@pytest.mark.asyncio
async def test_first_study_turn_confirms_an_outlined_course_still_planned(tmp_path, monkeypatch):
    store, course, coordinator, state = await _context(tmp_path, monkeypatch, outline=True)
    assert store.get_course(course.course_id).path_status == "designing"
    await coordinator.confirm_for_study(state, "study")
    assert store.get_course(course.course_id).path_status == "final"
    assert state.course.path_status == "final"
    await coordinator.confirm_for_study(state, "study")
    assert store.get_course(course.course_id).path_status == "final"


@pytest.mark.asyncio
async def test_outline_turn_and_course_without_outline_stay_planned(tmp_path, monkeypatch):
    store, course, coordinator, state = await _context(tmp_path, monkeypatch, outline=True)
    await coordinator.confirm_for_study(state, "outline")
    assert store.get_course(course.course_id).path_status == "designing"
    store, course, coordinator, state = await _context(
        tmp_path / "bare", monkeypatch, outline=False
    )
    await coordinator.confirm_for_study(state, "study")
    assert store.get_course(course.course_id).path_status == "draft"


@pytest.mark.asyncio
async def test_a_failed_confirmation_does_not_fail_the_turn(tmp_path, monkeypatch, caplog):
    store, course, coordinator, state = await _context(tmp_path, monkeypatch, outline=True)

    def refuse(_course_id):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(store, "confirm_path", refuse)
    await coordinator.confirm_for_study(state, "study")
    assert store.get_course(course.course_id).path_status == "designing"
    assert "could not be confirmed" in caplog.text


@pytest.mark.asyncio
async def test_an_outlined_draft_is_confirmed_and_a_final_course_is_not_rewritten(
    tmp_path, monkeypatch
):
    store, course, coordinator, state = await _context(tmp_path, monkeypatch, outline=True)
    with store._write() as conn:
        conn.execute(
            "UPDATE tm_courses SET path_status='draft' WHERE course_id=?", (course.course_id,)
        )
    state = await coordinator.read_context("session-a")
    await coordinator.confirm_for_study(state, "")
    confirmed = store.get_course(course.course_id)
    assert confirmed.path_status == "final"
    calls = []
    monkeypatch.setattr(store, "confirm_path", lambda course_id: calls.append(course_id))
    await coordinator.confirm_for_study(state, "study")
    assert calls == []
    assert store.get_course(course.course_id).revision == confirmed.revision


@pytest.mark.asyncio
@pytest.mark.parametrize(("capability", "confirms"), [("tm_mastery", True), ("chat", False)])
async def test_course_context_confirms_only_on_a_tm_mastery_turn(monkeypatch, capability, confirms):
    from types import SimpleNamespace

    from deeptutor.learning.turn_hooks import CourseContextRequest
    from deeptutor.learning.turn_operations import AcademicTurnService

    service = AcademicTurnService.__new__(AcademicTurnService)
    calls = []

    class Sessions:
        async def list_active_turns(self, _session_id):
            return [{"id": "turn-a", "capability": capability}]

    class Coordinator:
        async def read_context(self, _session_id):
            return SimpleNamespace(status="bound", course=None, path_id="p", turn_id="", message="")

        async def confirm_for_study(self, state, mode):
            calls.append(mode)

    service.execution = SimpleNamespace(sessions=Sessions())
    service.coordinator = Coordinator()
    service._states = {}
    monkeypatch.setattr(service, "_context", lambda *args, **kwargs: None)
    await service.course_context(CourseContextRequest(session_id="s", mode="study"))
    assert calls == (["study"] if confirms else [])
