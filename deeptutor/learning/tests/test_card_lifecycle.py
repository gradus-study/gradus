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




def _status(service, qid):
    return service.store.mutate("p1", lambda tx: tx.get_interaction(qid).status)[1]






















def _bind(service, session):
    service.store.bind_session("p1", session, owns_path=False)






def test_chat_delete_clears_a_pending_question_with_no_interaction_row(service):
    progress = service.store.load("p1")
    progress.pending_question = PendingQuestion(
        question_id="orphan", knowledge_point_id="kp1", module_id="m1", prompt="Q?"
    )
    service.save(progress)
    _bind(service, "s1")

    service.store.detach_session(
        user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1"
    )

    assert service.store.load("p1").pending_question is None


def test_a_failing_abandon_step_does_not_stop_the_detach(service, monkeypatch):
    _bind(service, "s1")

    def boom(*_a, **_k):
        raise RuntimeError("abandon failed")

    monkeypatch.setattr(service.store, "abandon_for_deleted_session", boom)
    service.store.detach_session(
        user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id="s1"
    )

    assert service.store.list_session_ids("p1") == []
