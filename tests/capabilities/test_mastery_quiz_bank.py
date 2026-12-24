"""Native ``mastery_quiz`` serves question-bank items and never writes a question.

Synthetic bank in a temporary directory; no network, no model. The tool selects by objective and question type,
leaves out what the learner already did or skipped, and shows the stored question unchanged.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from deeptutor.capabilities.mastery import tools
from deeptutor.capabilities.mastery.loop import MasteryLoopCapability
from deeptutor.capabilities.mastery.tools import MasterySkipQuestionTool
from deeptutor.core.context import UnifiedContext
from deeptutor.learning import semantic_assessment
from deeptutor.learning.models import (
    InteractionStatus,
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
)
from deeptutor.learning.qbank import store as qbank_store
from deeptutor.learning.qbank.practice import PickRequest, QuestionBankPicker
from deeptutor.learning.qbank.service import seen_exercise_ids
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from tests.acceptance.question_bank.harness import (
    CHOICE_OPTIONS,
    add_source,
    expected_item_id,
    item,
    solution,
)

PATH = "bank-path"
KP = "kp-sort"
KP_NAME = "SYNTH-kp-1"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    learning = LearningStore(root=tmp_path / "learning")
    monkeypatch.setattr(tools, "_new_service", lambda: LearningService(learning))
    qb_path = tmp_path / "qb" / "qb.sqlite3"
    monkeypatch.setattr(qbank_store, "default_db_path", lambda: qb_path)
    jev_calls: list[int] = []

    async def no_model(questions, *, client=None):
        jev_calls.append(len(questions))

    monkeypatch.setattr(semantic_assessment, "route_questions", no_model)
    LearningService(learning).save(
        LearningProgress(
            book_id=PATH,
            modules=[
                LearningModule(
                    id="m",
                    name="SYNTH module",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(id=KP, name=KP_NAME, module_id="m", type=KnowledgeType.MEMORY)
                    ],
                )
            ],
        )
    )
    bank = qbank_store.QuestionBankStore()
    add_source(bank, "src-a", kind="textbook", document_key="doc-a")
    return {"learning": learning, "bank": bank, "jev_calls": jev_calls}


def _fill(bank, rows, solutions, source="src-a"):
    bank.upsert_batch(source, rows, solutions)


async def _register_bank_card(env):
    """Set up a stored bank card through the service for skip/seen coverage."""
    outcome = await QuestionBankPicker().pick_async(PickRequest(kp_labels=(KP_NAME,)))
    assert outcome.question is not None
    pending = outcome.question
    pending.knowledge_point_id = KP
    pending.module_id = "m"
    service = LearningService(env["learning"])
    _progress, interaction, _created = service.register_question(PATH, pending)
    service.mark_question_awaiting(PATH, interaction_id=interaction.interaction_id)

























@pytest.mark.asyncio
async def test_skipping_a_card_records_the_exercise_for_seen_ids(env) -> None:
    _fill(env["bank"], [item("1.1", qtype="short", kp_labels=[KP_NAME])], [solution("1.1")])
    await _register_bank_card(env)
    exercise_id = expected_item_id("src-a", "1.1")
    assert exercise_id not in seen_exercise_ids(env["learning"])

    skipped = await MasterySkipQuestionTool().execute(_mastery_path_id=PATH, _session_id="s1", _turn_id="t1")
    assert json.loads(skipped.content)["skipped"] is True
    assert exercise_id in seen_exercise_ids(env["learning"])
    # The skip is not an attempt: no grade columns are written.
    with sqlite3.connect(env["learning"].db_path) as conn:
        row = conn.execute(
            "SELECT path_id, kp_id, independent, attempt_index, exercise_id FROM tm_attempt_meta"
        ).fetchone()
    assert row == (PATH, KP, None, None, exercise_id)
    with sqlite3.connect(env["learning"].db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tm_events").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_skipping_a_non_bank_card_writes_no_record(env) -> None:
    from deeptutor.learning.tests.quiz_registration import register_quiz

    await register_quiz(
        _mastery_path_id=PATH, knowledge_point_id=KP, question="SYNTH q?", expected_answer="x"
    )
    await MasterySkipQuestionTool().execute(_mastery_path_id=PATH)
    with sqlite3.connect(env["learning"].db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tm_attempt_meta").fetchone()[0] == 0
    assert env["learning"].get_active_interaction(PATH) is None


def test_record_skips_are_idempotent_and_scoped_by_the_turn_record(env) -> None:
    from deeptutor.learning.learning_data import AttemptRecord, LearningDataStore

    record = AttemptRecord(
        question_id="q1", interaction_id="i1", kp_id=KP, result="skipped", exercise_id="ex-9"
    )
    store = LearningDataStore(env["learning"])
    kwargs = {"path_id": PATH, "session_id": "s", "turn_id": "t", "skipped": [record]}
    assert store.record_exercise_skips(**kwargs) == 1
    assert store.record_exercise_skips(**kwargs) == 0
    blank = AttemptRecord(question_id="q2", interaction_id="i2", kp_id=KP, result="skipped")
    assert store.record_exercise_skips(**{**kwargs, "skipped": [blank]}) == 0
    assert seen_exercise_ids(env["learning"], PATH) == {"ex-9"}


@pytest.mark.asyncio
async def test_done_ids_include_graded_cards_of_the_path_without_a_course(env) -> None:
    _fill(env["bank"], [item("1.1", qtype="short", kp_labels=[KP_NAME])], [solution("1.1")])
    await _register_bank_card(env)
    done = await QuestionBankPicker.done_ids_async(env["learning"], path_id=PATH)
    assert done == {expected_item_id("src-a", "1.1")}
    assert await QuestionBankPicker.done_ids_async(env["learning"]) == set()








@pytest.mark.asyncio
async def test_rest_skip_on_one_path_stops_the_item_on_another_path(env) -> None:
    other = LearningService(env["learning"])
    other.save(
        LearningProgress(
            book_id="path-b",
            modules=[
                LearningModule(
                    id="m",
                    name="SYNTH module",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(id=KP, name=KP_NAME, module_id="m", type=KnowledgeType.MEMORY)
                    ],
                )
            ],
        )
    )
    _fill(env["bank"], [item("1.1", qtype="short", kp_labels=[KP_NAME])], [solution("1.1")])
    await _register_bank_card(env)
    # The REST endpoint skips through the same service call.
    _progress, skipped = LearningService(env["learning"]).skip_active_question(PATH)
    assert skipped is True
    picker = QuestionBankPicker()
    done = await picker.done_ids_async(env["learning"], path_id="path-b")
    on_b = await picker.pick_async(PickRequest(kp_labels=(KP_NAME,), exclude_item_ids=frozenset(done)))
    assert on_b.question is None
    assert on_b.reason == "qb_exhausted"


def test_rest_endpoint_and_tool_use_the_recording_skip() -> None:
    import inspect

    from deeptutor.api.routers import mastery_path

    assert "skip_active_question" in inspect.getsource(mastery_path.skip_pending_question)


@pytest.mark.asyncio
async def test_system_abandon_records_no_skip(env) -> None:
    _fill(env["bank"], [item("1.1", qtype="short", kp_labels=[KP_NAME])], [solution("1.1")])
    await _register_bank_card(env)
    LearningService(env["learning"]).abandon_active_question(PATH)
    assert seen_exercise_ids(env["learning"]) == set()
