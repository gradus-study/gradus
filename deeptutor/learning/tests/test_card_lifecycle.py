"""Answer cards follow the chat lifecycle (synthetic fixtures only)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.learning.models import (
    InteractionStatus,
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
    PendingQuestion,
)
from deeptutor.learning.policy import next_objective
from deeptutor.learning.scheduler import SpacedRepetitionScheduler
from deeptutor.learning.service import ForeignSessionInteractionError, LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.services.workspace.context import current_workspace_id


@pytest.fixture
def service(tmp_path):
    svc = LearningService(LearningStore(root=tmp_path))
    progress = LearningProgress(book_id="p1")
    progress.modules = [
        LearningModule(
            id="m1",
            name="M1",
            order=0,
            knowledge_points=[
                KnowledgePoint(id="kp1", name="KP1", type=KnowledgeType.CONCEPT, module_id="m1"),
                KnowledgePoint(id="kp2", name="KP2", type=KnowledgeType.CONCEPT, module_id="m1"),
            ],
        )
    ]
    svc.save(progress)
    return svc


def _pose(service, qid="q1", kp="kp1", *, session="s1", turn="t1", awaiting=True):
    service.register_question(
        "p1",
        PendingQuestion(
            question_id=qid, knowledge_point_id=kp, module_id="m1", prompt="Q?", expected_answer="a"
        ),
        session_id=session,
        turn_id=turn,
    )
    if awaiting:
        service.mark_question_awaiting("p1", interaction_id=qid, session_id=session, turn_id=turn)


def _status(service, qid):
    return service.store.mutate("p1", lambda tx: tx.get_interaction(qid).status)[1]


def test_detaching_a_chat_abandons_its_open_card_and_unblocks_the_path(service):
    _pose(service)
    assert next_objective(service.store.load("p1")).action == "answer_pending"

    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    assert _status(service, "q1") == InteractionStatus.ABANDONED
    progress = service.store.load("p1")
    assert progress.pending_question is None
    assert next_objective(progress).action != "answer_pending"
    assert service.store.mutate("p1", lambda tx: tx.active_interaction())[1] is None
    assert not progress.quiz_attempts


def test_detach_abandons_an_answered_but_not_final_card(service):
    _pose(service)
    service.record_question_answer(
        "p1", "maybe", interaction_id="q1", session_id="s1", turn_id="t2"
    )
    assert _status(service, "q1") == InteractionStatus.ANSWERED

    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    assert _status(service, "q1") == InteractionStatus.ABANDONED
    assert service.store.load("p1").pending_question is None


def test_detach_keeps_graded_cards_and_their_evidence(service):
    _pose(service)
    service.grade_interaction(
        "p1",
        answer="a",
        question_id="q1",
        answer_for_grading="a",
        scheduler=SpacedRepetitionScheduler(),
        session_id="s1",
        turn_id="t1",
    )
    graded = _status(service, "q1")
    attempts = len(service.store.load("p1").quiz_attempts)

    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    assert _status(service, "q1") == graded
    assert len(service.store.load("p1").quiz_attempts) == attempts


def test_deletion_event_keeps_graded_cards_evidence_and_mastery(service):
    from deeptutor.learning.session_cleanup import AcademicSessionCleanup
    from deeptutor.services.session.deletion_outbox import deleted_event
    from deeptutor.services.session.events import SessionScope

    _pose(service)
    service.grade_interaction(
        "p1",
        answer="a",
        question_id="q1",
        answer_for_grading="a",
        scheduler=SpacedRepetitionScheduler(),
        session_id="s1",
        turn_id="t1",
    )
    before = service.store.load("p1").model_dump()
    with service.store._db.connect() as conn:
        evidence = [tuple(row) for row in conn.execute("SELECT * FROM mastery_learning_evidence")]
    scope = SessionScope("u", "w")
    cleanup = AcademicSessionCleanup(scope, lambda: service.store)
    event = deleted_event(scope, "s1")
    cleanup(event)
    cleanup(event)
    assert service.store.load("p1").model_dump() == before
    with service.store._db.connect() as conn:
        assert [
            tuple(row) for row in conn.execute("SELECT * FROM mastery_learning_evidence")
        ] == evidence


def test_detach_leaves_another_chats_card_alone(service):
    _pose(service, session="s2", turn="t9")

    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    assert _status(service, "q1") == InteractionStatus.AWAITING_INPUT
    assert service.store.load("p1").pending_question is not None


def test_abandoning_by_turn_only_touches_the_cards_those_turns_posed(service):
    _pose(service, "q1", "kp1", turn="t1")
    service.store.mutate("p1", lambda tx: tx.abandon_session_interactions("s1", ["t1"]))
    _pose(service, "q2", "kp2", turn="t2")

    assert service.store.abandon_session_interactions("s1", ["t-other"]) == []
    assert service.store.abandon_session_interactions("s1", []) == []
    assert service.store.abandon_session_interactions("s1", ["t2"]) == ["q2"]
    assert _status(service, "q1") == InteractionStatus.ABANDONED
    assert _status(service, "q2") == InteractionStatus.ABANDONED
    assert service.store.load("p1").pending_question is None


def test_a_graded_card_survives_turn_abandonment(service):
    _pose(service)
    service.grade_interaction(
        "p1",
        answer="a",
        question_id="q1",
        answer_for_grading="a",
        scheduler=SpacedRepetitionScheduler(),
        session_id="s1",
        turn_id="t1",
    )
    before = _status(service, "q1")

    assert service.store.abandon_session_interactions("s1", ["t1"]) == []
    assert _status(service, "q1") == before


def test_answering_from_another_chat_is_rejected_without_reassigning(service):
    _pose(service)

    with pytest.raises(ForeignSessionInteractionError):
        service.record_question_answer(
            "p1", "a", interaction_id="q1", session_id="s2", turn_id="t5"
        )
    with pytest.raises(ForeignSessionInteractionError):
        service.grade_interaction(
            "p1",
            answer="a",
            question_id="q1",
            answer_for_grading="a",
            scheduler=SpacedRepetitionScheduler(),
            session_id="s2",
        )
    with pytest.raises(ForeignSessionInteractionError):
        service.mark_question_awaiting("p1", interaction_id="q1", session_id="s2")

    interaction = service.store.mutate("p1", lambda tx: tx.get_interaction("q1"))[1]
    assert interaction.session_id == "s1"
    assert interaction.status == InteractionStatus.AWAITING_INPUT
    assert not service.store.load("p1").quiz_attempts


def test_answering_in_the_owning_chat_still_works(service):
    _pose(service, awaiting=False)
    service.record_question_answer("p1", "a", interaction_id="q1", session_id="s1", turn_id="t2")
    assert _status(service, "q1") == InteractionStatus.ANSWERED


def test_turn_abandon_keys_on_the_posing_turn_not_the_answering_turn(service):
    _pose(service, turn="t1")
    service.record_question_answer(
        "p1", "maybe", interaction_id="q1", session_id="s1", turn_id="t2"
    )
    assert _status(service, "q1") == InteractionStatus.ANSWERED

    assert service.store.abandon_session_interactions("s1", ["t2"]) == []
    assert _status(service, "q1") == InteractionStatus.ANSWERED
    assert service.store.load("p1").pending_question is not None

    assert service.store.abandon_session_interactions("s1", ["t1"]) == ["q1"]
    progress = service.store.load("p1")
    assert progress.pending_question is None
    assert next_objective(progress).action != "answer_pending"
    events = [e for e in service.store.list_events("p1") if e.event_type == "interaction.abandoned"]
    assert events[-1].payload["reason"] == "turn_removed"
    assert events[-1].payload["turn_id"] == "t1"


def _bind(service, session):
    service.store.bind_session("p1", session, owns_path=False)


def test_chat_delete_abandons_unowned_legacy_cards_on_a_solely_bound_path(service):
    _pose(service, session="", turn="")
    _bind(service, "s1")

    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    assert _status(service, "q1") == InteractionStatus.ABANDONED
    assert service.store.load("p1").pending_question is None


def test_chat_delete_keeps_unowned_cards_when_another_chat_shares_the_path(service):
    _pose(service, session="", turn="")
    _bind(service, "s1")
    _bind(service, "s2")

    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    assert _status(service, "q1") != InteractionStatus.ABANDONED


def test_chat_delete_clears_a_pending_question_with_no_interaction_row(service):
    progress = service.store.load("p1")
    progress.pending_question = PendingQuestion(
        question_id="orphan", knowledge_point_id="kp1", module_id="m1", prompt="Q?"
    )
    service.save(progress)
    _bind(service, "s1")

    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    assert service.store.load("p1").pending_question is None


def test_a_failing_abandon_step_does_not_stop_the_detach(service, monkeypatch):
    _bind(service, "s1")

    def boom(*_a, **_k):
        raise RuntimeError("abandon failed")

    monkeypatch.setattr(service.store, "abandon_for_deleted_session", boom)
    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    assert service.store.list_session_ids("p1") == []


def test_recording_an_answer_on_an_abandoned_card_is_refused(service):
    from deeptutor.learning.service import NoPendingInteractionError

    _pose(service)
    service.store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1")

    with pytest.raises(NoPendingInteractionError):
        service.record_question_answer("p1", "a", interaction_id="q1", session_id="s1")
