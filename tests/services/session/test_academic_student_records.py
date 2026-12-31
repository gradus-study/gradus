"""Real turn admission, teaching handoff, academic tools and durable student removals."""

import json

import pytest

from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.capabilities.academic.pipeline import AcademicLoopPipeline
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import TraitStore
from deeptutor.services.session.ports import adapt_session_store
from tests.capabilities.test_academic_agent import _call, _model, _say  # noqa: F401
from tests.learning.test_trait_store import draft, observation
from tests.services.session.runtime_test_helpers import turn_application_service
from tests.services.session.test_academic_courses import Script
from tests.services.session.test_academic_turn_history import (  # noqa: F401
    env,
    lesson,
    real_history,
    talk,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("real_history")]


@pytest.mark.parametrize("remove", ["trait", "evidence"])
async def test_handoff_reads_and_deletes_then_next_teaching_turn_has_no_trait(
    talk,
    monkeypatch,
    remove,  # noqa: F811
):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    monkeypatch.setenv("TM_SERVICE_ACCEPT_HANDOFF", "true")
    body = await talk.lesson.ask("Synthetic independent attempt.")
    store = LearningStore()
    traits = TraitStore(store._db, scope=store.scope)
    saved = traits.create(
        draft(
            observation(
                body["session_id"],
                turn_ids=[body["turn_id"]],
                quote_turn_id=body["turn_id"],
                learner_quote="Synthetic independent attempt.",
            )
        ),
        now=1,
    )
    reader = adapt_session_store(talk.turns.store).reader
    monkeypatch.setattr("deeptutor.learning.student_records.session_source_reader", lambda: reader)
    monkeypatch.setattr("deeptutor.learning.learner_record.session_source_reader", lambda: reader)
    # Configure the service boundary to the harness's real temporary learning database.
    monkeypatch.setattr(
        LearningService, "for_point_learning_reads", classmethod(lambda cls: cls(LearningStore()))
    )
    before = await LearningService(store).build_learner_record(
        snapshot=None, course_name=None, session_id=talk.lesson.sid
    )
    assert len(before.summary["traits"]) == 1

    def deletion(messages):
        payload = json.loads(
            next(m["content"] for m in messages if m.get("tool_call_id") == "read")
        )
        [trait] = payload["traits"]
        assert trait["statement"] == saved["statement"]
        if remove == "trait":
            return _call("delete_learning_trait", "delete", trait_id=trait["id"])
        return _call(
            "delete_record_evidence", "delete", evidence_id=trait["evidence"][0]["evidence_id"]
        )

    client = Script(_call("read_student_records", "read"), deletion, _say("已删除这条记录。"))
    monkeypatch.setattr(AcademicLoopPipeline, "_build_openai_client", lambda _: client)

    async def handoff(_self, payload):
        yield {"type": "handoff", "data": {"request": "Delete the student's named record."}}
        yield {"type": "done", "data": {key: payload[key] for key in ("session_id", "turn_id")}}

    application = turn_application_service(talk.turns.runtime)
    with monkeypatch.context() as patch:
        patch.setattr(TmServiceClient, "stream", handoff)
        _, turn = await application.start_turn(
            talk.turns.payload(talk.lesson.sid, "你记了我什么？删掉那条。")
        )
        await talk.turns.drain(turn["id"])
    assert await talk.status(turn["id"]) == "completed"
    assert json.loads(client.result("delete"))["status"] == "deleted"
    assert traits.read(saved["id"]) is None
    assert not [
        event
        for event in talk.turns.events_for(turn["id"])
        if (event.metadata.get("tool_metadata") or {}).get("ask_user")
    ]
    after = await talk.lesson.ask("Now continue with a new synthetic question.")
    assert after["metadata"]["deeptutor"]["learner_record"]["traits"] == []
