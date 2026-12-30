"""Answers the learner has seen.

The tutor sends one ``hint_given`` event per exposure. ``kind = "answer_shown"`` names bank items
(``payload.exercise_ids``, the question-bank item ids): they leave later cards (``seen_exercise_ids``) and a later
attempt on one is not independent. ``kind = "chapter_answers_seen"`` names one chapter (``document_key`` and
``chapter_key``): its items leave later cards, scoring is unchanged. Exposures are kept in ``tm_answer_exposures``
and survive failed, cancelled and superseded turns. All data is synthetic.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from deeptutor.access import knowledge as knowledge_access
from deeptutor.access.account import get_current_user
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.learning_data import AttemptRecord, LearningDataStore
from deeptutor.learning.learning_ingest import IngestRequest, LearningPayloadFilter
from deeptutor.learning.models import PendingOption, PendingQuestion
from deeptutor.learning.qbank.service import QuestionBankService, SelectQuery, seen_exercise_ids
from deeptutor.learning.qbank.store import QuestionBankStore
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from tests._support.learning_progress import learning_progress as _progress
from tests.acceptance.question_bank.harness import SRC_A, add_source, item, solution

#: The current user's id: ingest (``LearningIngestBuffer.request``) and grading (``_apply_answer_shown``) both
#: take the learner from the request context, so the synthetic events are recorded under it.
LEARNER = "evidence-learner"
SHOWN = "a" * 32
OTHER = "b" * 32


@pytest.fixture(autouse=True)
def learner_context(make_user):
    from deeptutor.access.account import account_context

    make_user(LEARNER)
    with account_context(LEARNER):
        yield


def _answer_shown(
    seq: int, exercise_ids: list[Any], *, turn_id: str = "turn-ans"
) -> dict[str, Any]:
    """The envelope the tutor builds (``learning_moves.answer_shown_data``): no move, no knowledge point."""
    return {
        "schema": "tm.learning_event.v4",
        "session_id": "session-1",
        "turn_id": turn_id,
        "course_id": "",
        "seq": seq,
        "event_type": "hint_given",
        "phase": "performance",
        "move": "",
        "move_subtype": "answer_shown",
        "move_vocab_version": "",
        "kp_id": "",
        "payload": {
            "exercise_ids": exercise_ids,
            "kind": "answer_shown",
            "source": "answer_request",
        },
        "created_at": 1.0,
    }


def _chapter_seen(
    seq: int, document_key: Any, chapter_key: Any, *, turn_id: str = "turn-ans"
) -> dict[str, Any]:
    envelope = _answer_shown(seq, [], turn_id=turn_id)
    envelope["move_subtype"] = "chapter_answers_seen"
    envelope["payload"] = {
        "document_key": document_key,
        "chapter_key": chapter_key,
        "kind": "chapter_answers_seen",
        "source": "answer_request",
    }
    return envelope


def _ingest_events(
    store: LearningStore,
    events: list[dict[str, Any]],
    *,
    user_id: str = LEARNER,
    turn_id: str = "turn-ans",
    outcome: str = "done",
) -> Any:
    return LearningDataStore(store).ingest(
        IngestRequest(
            session_id="session-1",
            turn_id=turn_id,
            course_id="",
            learner_message="把 39.4 的答案给我",
            user_id=user_id,
            workspace_id="",
            events=events,
            outcome=outcome,
        )
    )


def _ingest(store: LearningStore, exercise_ids: list[Any], *, user_id: str = LEARNER) -> None:
    if user_id != LEARNER:
        # Historical foreign/blank rows test read isolation, not authorization to ingest them.
        with sqlite3.connect(store.db_path) as conn:
            for index, exercise_id in enumerate(exercise_ids):
                conn.execute(
                    "INSERT INTO tm_answer_exposures "
                    "(event_id,kind,exercise_id,user_id,workspace_id,session_id,turn_id,created_at) "
                    "VALUES (?,'answer_shown',?,?,?,'session-1','turn-ans',1)",
                    (f"fixture-{index}", exercise_id, user_id, ""),
                )
        return
    result = _ingest_events(store, [_answer_shown(0, exercise_ids)], user_id=user_id)
    assert result.events_count == 1, result


def _exposures(store: LearningStore) -> list[tuple[str, str, str, str, str]]:
    with sqlite3.connect(store.db_path) as conn:
        return conn.execute(
            "SELECT kind, exercise_id, document_key, chapter_key, user_id FROM tm_answer_exposures ORDER BY id"
        ).fetchall()


def _attempt_independent(store: LearningStore, exercise_id: str, *, path_id: str = "path-x") -> int:
    LearningDataStore(store).record_attempts(
        session_id="session-9",
        turn_id=f"turn-{exercise_id[:4]}-{path_id}",
        path_id=path_id,
        attempts=[
            AttemptRecord(
                question_id=f"q-{exercise_id[:4]}",
                interaction_id=f"int-{exercise_id[:4]}",
                kp_id="kp1",
                result="correct",
                exercise_id=exercise_id,
            )
        ],
        user_id=LEARNER,
        workspace_id="",
    )
    with sqlite3.connect(store.db_path) as conn:
        row = conn.execute(
            "SELECT independent FROM tm_attempt_meta WHERE exercise_id = ? AND path_id = ?",
            (exercise_id, path_id),
        ).fetchone()
    return int(row[0])


def _bank_card(
    exercise_id: str, *, question_id: str = "qb-card", practice_only: bool = False
) -> PendingQuestion:
    provenance: dict[str, Any] = {"source_type": "textbook", "exercise_id": exercise_id}
    if practice_only:
        provenance["practice_only"] = True
    return PendingQuestion(
        question_id=question_id,
        knowledge_point_id="kp1",
        module_id="m1",
        prompt="SYNTH stem",
        question_type="choice",
        options=[PendingOption(label="A", body="one"), PendingOption(label="B", body="two")],
        expected_answer="A",
        provenance=provenance,
    )


def _grade(store: LearningStore, card: PendingQuestion) -> tuple[Any, Any]:
    service = LearningService(store)
    if service.store.load("path1") is None:
        service.save(_progress())
    active = _active_id(service)
    if active:
        service.register_question(
            "path1", card, pending_action="replace", replace_question_id=active
        )
    else:
        service.register_question("path1", card)
    progress, interaction, _replayed = service.grade_interaction(
        "path1", answer="A", question_id=card.question_id
    )
    return progress, interaction


def _active_id(service: LearningService) -> str:
    active = service.store.get_active_interaction("path1")
    return active.interaction_id if active is not None else ""


@pytest.fixture
def store(tmp_path: Path) -> LearningStore:
    return LearningStore(root=tmp_path / "learner" / "learning")


# ---- the event is stored and the item leaves later cards ------------------------------------------------------


def test_answer_shown_event_is_stored_with_its_exercise_ids(store: LearningStore) -> None:
    _ingest(store, [SHOWN])
    with sqlite3.connect(store.db_path) as conn:
        rows = conn.execute(
            "SELECT event_type, move_subtype, payload_json FROM tm_events WHERE producer = 'tm'"
        ).fetchall()
    assert len(rows) == 1
    event_type, subtype, payload_json = rows[0]
    assert (event_type, subtype) == ("hint_given", "answer_shown")
    assert json.loads(payload_json)["exercise_ids"] == [SHOWN]


def test_shown_item_is_seen_and_excluded_from_later_cards(
    store: LearningStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(knowledge_access, "resolve_kb", lambda *_a, **_k: object())
    bank = QuestionBankStore(tmp_path / "qb" / "qb.sqlite3")
    add_source(bank, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    bank.upsert_batch(
        SRC_A, [item("39.4"), item("39.5", ordinal=2)], [solution("39.4"), solution("39.5")]
    )
    query = SelectQuery(limit=50, kb_names=("kb-a",))
    by_label = {
        view.number_label: view.item_id for view in QuestionBankService(bank).select(query).items
    }

    assert seen_exercise_ids(store, "path1") == set()
    _ingest(store, [by_label["39.4"]])
    seen = seen_exercise_ids(store, "path1")
    assert seen == {by_label["39.4"]}
    # The answer was shown on any path: every path of this learner treats the item as seen.
    assert seen_exercise_ids(store, "another-path") == {by_label["39.4"]}

    later = QuestionBankService(bank).select(
        SelectQuery(limit=50, kb_names=("kb-a",), exclude_item_ids=tuple(sorted(seen)))
    )
    assert [view.number_label for view in later.items] == ["39.5"]


def test_seen_ids_still_include_this_paths_attempts(store: LearningStore) -> None:
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT INTO tm_attempt_meta (attempt_ref, path_id, exercise_id) VALUES ('ref-1', 'path1', ?)",
            (OTHER,),
        )
    _ingest(store, [SHOWN])
    assert seen_exercise_ids(store, "path1") == {SHOWN, OTHER}


# ---- a later attempt on the shown item is not independent; other items are unaffected -------------------------


def test_later_attempt_on_a_shown_item_is_not_independent(store: LearningStore) -> None:
    _ingest(store, [SHOWN])
    progress, interaction = _grade(store, _bank_card(SHOWN))
    assert interaction.result["is_correct"] is True
    assert interaction.result["independent"] is False
    assert progress.quiz_attempts[-1].independent is False
    # An untouched objective starts at θ0 = 1000, whose 0..1 projection
    # is the baseline. A shown answer leaves that baseline untouched.
    baseline = LearningService(store).calculate_mastery(_progress(), "kp1")
    assert progress.mastery_levels.get("kp1") == baseline
    assert LearningService(store).calculate_mastery(progress, "kp1") == baseline


def test_attempt_on_another_item_stays_independent(store: LearningStore) -> None:
    _ingest(store, [SHOWN])
    progress, interaction = _grade(store, _bank_card(OTHER))
    assert interaction.result["independent"] is True
    assert progress.quiz_attempts[-1].independent is True


def test_attempt_meta_marks_only_the_shown_item_not_independent(store: LearningStore) -> None:
    _ingest(store, [SHOWN])
    data = LearningDataStore(store)
    for index, exercise_id in enumerate((SHOWN, OTHER)):
        data.record_attempts(
            session_id=f"session-{index + 2}",
            turn_id=f"turn-{index}",
            path_id=f"path-{index}",
            attempts=[
                AttemptRecord(
                    question_id=f"q-{index}",
                    interaction_id=f"int-{index}",
                    kp_id="kp1",
                    result="correct",
                    exercise_id=exercise_id,
                )
            ],
            user_id=LEARNER,
            workspace_id="",
        )
    with sqlite3.connect(store.db_path) as conn:
        rows = dict(conn.execute("SELECT exercise_id, independent FROM tm_attempt_meta").fetchall())
    assert rows == {SHOWN: 0, OTHER: 1}


def test_a_card_without_an_exercise_id_is_unaffected(store: LearningStore) -> None:
    _ingest(store, [SHOWN])
    card = _bank_card("")
    card.provenance.pop("exercise_id")
    _progress_after, interaction = _grade(store, card)
    assert interaction.result["independent"] is True


# ---- per-user isolation ------------------------------------------------------------------------------------


def test_another_learners_shown_answer_does_not_touch_this_learner(tmp_path: Path) -> None:
    alice = LearningStore(root=tmp_path / "alice" / "learning")
    bob = LearningStore(root=tmp_path / "bob" / "learning")
    _ingest(alice, [SHOWN])  # each learner has their own store; grading runs as the current user

    assert seen_exercise_ids(alice, "path1") == {SHOWN}
    assert seen_exercise_ids(bob, "path1") == set()
    _progress_bob, bob_interaction = _grade(bob, _bank_card(SHOWN))
    assert bob_interaction.result["independent"] is True
    _progress_alice, alice_interaction = _grade(alice, _bank_card(SHOWN))
    assert alice_interaction.result["independent"] is False


# ---- the payload filter -----------------------------------------------------------------------------------


def test_exercise_ids_filter_keeps_at_most_32_id_like_values() -> None:
    payload_filter = LearningPayloadFilter()
    many = [f"{i:032x}" for i in range(40)]
    kept = payload_filter.apply({"exercise_ids": many})
    assert kept == {"exercise_ids": many[:32]}
    assert payload_filter.dropped == 8

    payload_filter = LearningPayloadFilter()
    kept = payload_filter.apply({"exercise_ids": [SHOWN, "has space", "x" * 129, 7, ""]})
    assert kept == {"exercise_ids": [SHOWN]}
    assert payload_filter.dropped == 4
    assert LearningPayloadFilter().apply({"exercise_ids": SHOWN}) == {}


# ---- the snapshot names the open card's exercise ----------------------------------------------------------


def test_snapshot_open_question_names_the_exercise_and_practice_flag() -> None:
    builder = MasterySnapshotBuilder()
    progress = _progress()
    progress.pending_question = _bank_card(SHOWN, practice_only=True)
    open_question = builder.from_progress(progress)["open_question"]
    assert open_question == {
        "question_id": "qb-card",
        "knowledge_point_id": "kp1",
        "question_type": "choice",
        "exercise_id": SHOWN,
        "practice_only": True,
    }


def test_snapshot_open_question_exercise_id_is_null_without_an_exercise() -> None:
    builder = MasterySnapshotBuilder()
    progress = _progress()
    card = _bank_card("")
    card.provenance = {}
    progress.pending_question = card
    open_question = builder.from_progress(progress)["open_question"]
    assert open_question["exercise_id"] is None
    assert open_question["practice_only"] is False
    assert set(open_question) == {
        "question_id",
        "knowledge_point_id",
        "question_type",
        "exercise_id",
        "practice_only",
    }


# ---- exposures are facts: kept in tm_answer_exposures, never voided -----------------------------------------


@pytest.mark.parametrize("outcome", ["cancelled", "failed"])
def test_exposure_of_a_stopped_or_failed_turn_is_kept(store: LearningStore, outcome: str) -> None:
    result = _ingest_events(store, [_answer_shown(0, [SHOWN])], outcome=outcome)
    # No AI-derived event is committed.
    assert result.status == "none" and result.events_count == 0
    assert _exposures(store) == [("answer_shown", SHOWN, "", "", LEARNER)]
    assert seen_exercise_ids(store, "path1") == {SHOWN}
    assert _attempt_independent(store, SHOWN) == 0
    _progress_after, interaction = _grade(store, _bank_card(SHOWN))
    assert interaction.result["independent"] is False


def test_exposure_survives_void_and_supersede(store: LearningStore) -> None:
    _ingest_events(store, [_answer_shown(0, [SHOWN], turn_id="turn-a")], turn_id="turn-a")
    _ingest_events(store, [_answer_shown(0, [OTHER], turn_id="turn-b")], turn_id="turn-b")
    with store._connect() as conn:
        from deeptutor.services.workspace.context import current_workspace_id

        LearningDataStore.void_failed_turn(
            conn,
            turn_id="turn-a",
            status="cancelled",
            user_id=get_current_user().id,
            workspace_id=current_workspace_id(),
        )
        LearningDataStore.supersede_turns(
            conn, session_id="session-1", turn_ids=["turn-b"], by_turn_id="turn-c"
        )
        conn.commit()
        live = conn.execute(
            "SELECT COUNT(*) FROM tm_events_effective WHERE producer = 'tm'"
        ).fetchone()[0]
        voided = conn.execute(
            "SELECT COUNT(*) FROM tm_events WHERE producer = 'tm' AND voided = 1"
        ).fetchone()[0]
    assert (live, voided) == (0, 2)  # both events are voided in tm_events ...
    assert {row[1] for row in _exposures(store)} == {SHOWN, OTHER}  # ... their exposures are not
    assert seen_exercise_ids(store, "path1") == {SHOWN, OTHER}
    assert _attempt_independent(store, SHOWN, path_id="path-a") == 0
    assert _attempt_independent(store, OTHER, path_id="path-b") == 0


def test_exposure_of_an_already_superseded_turn_is_kept(store: LearningStore) -> None:
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT INTO tm_turn_records (session_id, turn_id, path_id, status, superseded_by_turn_id, created_at) "
            "VALUES ('session-1', 'turn-ans', 'path1', 'superseded', 'turn-new', 1.0)"
        )
    result = _ingest_events(store, [_answer_shown(0, [SHOWN])])
    assert result.error == "turn_not_active" and result.events_count == 0
    assert _exposures(store) == [("answer_shown", SHOWN, "", "", LEARNER)]
    assert seen_exercise_ids(store, "another-path") == {SHOWN}


def test_ingesting_the_same_turn_twice_records_one_exposure(store: LearningStore) -> None:
    _ingest_events(store, [_answer_shown(0, [SHOWN, SHOWN])])
    _ingest_events(store, [_answer_shown(0, [SHOWN])], outcome="cancelled")
    assert _exposures(store) == [("answer_shown", SHOWN, "", "", LEARNER)]


def test_a_rejected_batch_records_no_exposure(store: LearningStore) -> None:
    event = _answer_shown(0, [SHOWN])
    event["session_id"] = "someone-elses-session"  # identity mismatch rejects the whole batch
    _ingest_events(store, [event])
    assert _exposures(store) == []


def test_other_hint_events_record_no_exposure(store: LearningStore) -> None:
    plain = _answer_shown(0, [SHOWN])
    plain["move_subtype"] = ""
    plain["payload"] = {"exercise_ids": [SHOWN], "kind": "hint", "source": "answer_request"}
    other_type = _answer_shown(1, [SHOWN])
    other_type["event_type"] = "validator_result"
    _ingest_events(store, [plain, other_type])
    assert _exposures(store) == []


# ---- seen exclusion works per user, across paths --------------------------------------------------------------


def test_exclusion_applies_across_paths_and_to_chat_turns(store: LearningStore) -> None:
    _ingest(store, [SHOWN])  # a chat turn: no turn record, empty path_id
    with sqlite3.connect(store.db_path) as conn:
        assert conn.execute("SELECT path_id FROM tm_answer_exposures").fetchone()[0] == ""
        conn.executemany(
            "INSERT INTO tm_attempt_meta (attempt_ref, path_id, exercise_id) VALUES (?, ?, ?)",
            [("ref-1", "path1", OTHER), ("ref-2", "path2", "c" * 32)],
        )
    assert seen_exercise_ids(store, "path1") == {SHOWN, OTHER}
    assert seen_exercise_ids(store, "path2") == {SHOWN, "c" * 32}
    assert seen_exercise_ids(store, "path-new") == {SHOWN}
    # No path: every path of this learner.
    assert seen_exercise_ids(store) == {SHOWN, OTHER, "c" * 32}


def test_rows_of_another_user_in_the_store_are_left_out(store: LearningStore) -> None:
    _ingest(store, [SHOWN], user_id="someone-else")
    assert seen_exercise_ids(store, "path1", user_id=LEARNER) == set()
    assert seen_exercise_ids(store, "path1", user_id="someone-else") == {SHOWN}
    assert _attempt_independent(store, SHOWN) == 1  # record_attempts reads as student-1


# ---- chapter scope: excluded from later cards, scoring unchanged ---------------------------------------------


def _chapter_bank(tmp_path: Path) -> tuple[QuestionBankStore, dict[str, str]]:
    bank = QuestionBankStore(tmp_path / "qb" / "qb.sqlite3")
    add_source(bank, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    bank.upsert_batch(
        SRC_A,
        [
            item("39.1", chapter_key="ch39", ordinal=1),
            item("39.2", chapter_key="ch39.2", ordinal=2),
            item("390.1", chapter_key="ch390", ordinal=3),
            item("40.1", chapter_key="ch40", ordinal=4),
            item("39.9", chapter_key="ch39", ordinal=5, document_key="doc-b"),
        ],
        [solution(n) for n in ("39.1", "39.2", "390.1", "40.1", "39.9")],
    )
    with bank._connect() as conn:
        ids = {
            str(r[0]): str(r[1]) for r in conn.execute("SELECT number_label, item_id FROM qb_items")
        }
    return bank, ids


def test_chapter_scope_excludes_its_items_without_scoring_change(
    store: LearningStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(knowledge_access, "resolve_kb", lambda *_a, **_k: object())
    bank, ids = _chapter_bank(tmp_path)
    result = _ingest_events(store, [_chapter_seen(0, "doc-a", "ch39")])
    assert result.events_count == 1 and result.rejected_count == 0
    assert _exposures(store) == [("chapter_answers_seen", "", "doc-a", "ch39", LEARNER)]

    seen = seen_exercise_ids(store, "path1", bank=bank)
    # Exact chapter key: not the sub-chapter ch39.2, not ch390, ch40 or the same key in doc-b.
    assert seen == {ids["39.1"]}
    assert seen_exercise_ids(store, "path1") == set()  # chapters resolve only against a bank
    later = QuestionBankService(bank).select(
        SelectQuery(limit=50, kb_names=("kb-a",), exclude_item_ids=tuple(sorted(seen)))
    )
    assert sorted(view.number_label for view in later.items) == ["39.2", "39.9", "390.1", "40.1"]

    # Scoring is unchanged: a later attempt on an item of that chapter is still independent.
    assert _attempt_independent(store, ids["39.1"]) == 1
    progress, interaction = _grade(store, _bank_card(ids["39.1"]))
    assert interaction.result["independent"] is True
    assert progress.quiz_attempts[-1].independent is True
    assert LearningService(store).calculate_mastery(progress, "kp1") > 0.0


def test_chapter_scope_needs_both_keys(store: LearningStore) -> None:
    _ingest_events(store, [_chapter_seen(0, "doc-a", ""), _chapter_seen(1, "", "ch39")])
    assert _exposures(store) == []


# ---- the grade path: a shown item never counts toward mastery -------------------------------------------------


def test_grade_path_records_a_shown_item_as_assisted_and_keeps_mastery(
    store: LearningStore,
) -> None:
    _ingest_events(store, [_answer_shown(0, [SHOWN])], outcome="cancelled")
    progress, interaction = _grade(store, _bank_card(SHOWN))
    assert interaction.result["is_correct"] is True and interaction.result["independent"] is False
    attempt = progress.quiz_attempts[-1]
    assert attempt.independent is False and not attempt.voided
    service = LearningService(store)
    assert service.calculate_mastery(progress, "kp1") == service.calculate_mastery(
        _progress(), "kp1"
    )
    assert progress.mastery_theta["kp1"] == 1000.0
    assert progress.learning_evidence[-1].hints_used >= 1
    assert progress.learning_evidence[-1].quality <= 0.6


# ---- the payload filter: chapter keys --------------------------------------------------------------------------


def test_chapter_one_does_not_exclude_chapter_one_point_two(
    store: LearningStore, tmp_path: Path
) -> None:
    bank = QuestionBankStore(tmp_path / "qb" / "qb.sqlite3")
    add_source(bank, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    bank.upsert_batch(
        SRC_A,
        [item("1.1", chapter_key="1", ordinal=1), item("1.2.1", chapter_key="1.2", ordinal=2)],
        [solution("1.1"), solution("1.2.1")],
    )
    with bank._connect() as conn:
        ids = {
            str(r[0]): str(r[1]) for r in conn.execute("SELECT number_label, item_id FROM qb_items")
        }
    _ingest_events(store, [_chapter_seen(0, "doc-a", "1")])
    assert seen_exercise_ids(store, bank=bank) == {ids["1.1"]}


def test_chapter_payload_keys_are_bounded() -> None:
    payload_filter = LearningPayloadFilter()
    payload = {
        "document_key": "教材/第三版 (2024).pdf".replace(" ", "_"),
        "chapter_key": "ch39.2",
        "kind": "chapter_answers_seen",
    }
    assert payload_filter.apply(payload) == payload
    assert payload_filter.dropped == 0
    # document_key: looser than an id (non-ASCII, parentheses), at most 256 characters.
    assert LearningPayloadFilter().apply({"document_key": "d" * 256}) == {"document_key": "d" * 256}

    payload_filter = LearningPayloadFilter()
    kept = payload_filter.apply(
        {"document_key": "d" * 257, "chapter_key": "第三章", "kind": "x" * 65, "exercise_ids": None}
    )
    assert kept == {}
    assert payload_filter.dropped == 4
    for bad in ("has space", "tab\tkey", "line\nkey", "nbsp\u00a0key", "del\x7fkey", ""):
        assert LearningPayloadFilter().apply({"document_key": bad}) == {}, bad
    assert LearningPayloadFilter().apply({"document_key": ["doc-a"], "chapter_key": 39}) == {}


def test_a_row_without_a_user_id_counts_for_this_learner(store: LearningStore) -> None:
    # Isolation comes from the per-user store; a row recorded without a user id is this learner's.
    _ingest(store, [SHOWN], user_id="")
    assert _exposures(store) == [("answer_shown", SHOWN, "", "", "")]
    assert seen_exercise_ids(store, "path1", user_id=LEARNER) == {SHOWN}
    assert _attempt_independent(store, SHOWN) == 0
    _progress_after, interaction = _grade(store, _bank_card(SHOWN))
    assert interaction.result["independent"] is False


def test_grading_reads_exposures_as_the_current_user(store: LearningStore) -> None:
    _ingest(store, [SHOWN], user_id="someone-else")
    _progress_after, interaction = _grade(store, _bank_card(SHOWN))
    assert interaction.result["independent"] is True


# ---- kind / move_subtype precedence -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "subtype", "expected"),
    [
        # payload.kind wins when it is an exposure kind (the provider's chapter example sends answer_shown).
        ("chapter_answers_seen", "answer_shown", [("chapter_answers_seen", "", "doc-a", "ch39")]),
        ("answer_shown", "chapter_answers_seen", [("answer_shown", SHOWN, "", "")]),
        # Otherwise move_subtype decides.
        ("hint", "answer_shown", [("answer_shown", SHOWN, "", "")]),
        (None, "chapter_answers_seen", [("chapter_answers_seen", "", "doc-a", "ch39")]),
        ("hint", "hint", []),
    ],
)
def test_payload_kind_takes_precedence_over_move_subtype(
    store: LearningStore, kind: str | None, subtype: str, expected: list[tuple[str, ...]]
) -> None:
    event = _answer_shown(0, [SHOWN])
    event["move_subtype"] = subtype
    event["payload"] = {"exercise_ids": [SHOWN], "document_key": "doc-a", "chapter_key": "ch39"}
    if kind is not None:
        event["payload"]["kind"] = kind
    _ingest_events(store, [event])
    assert [row[:4] for row in _exposures(store)] == expected


def test_item_ids_in_chapters_queries_in_chunks(tmp_path: Path) -> None:
    bank = QuestionBankStore(tmp_path / "qb" / "qb.sqlite3")
    add_source(bank, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    bank.upsert_batch(
        SRC_A,
        [item("1.1", chapter_key="ch1", ordinal=1), item("900.1", chapter_key="ch900", ordinal=2)],
        [solution("1.1"), solution("900.1")],
    )
    with bank._connect() as conn:
        ids = {
            str(r[0]): str(r[1]) for r in conn.execute("SELECT number_label, item_id FROM qb_items")
        }
    chapters = [
        ("doc-a", f"ch{i}") for i in range(1, 1001)
    ]  # 1000 chapters: three queries of at most 400
    assert QuestionBankStore.CHAPTERS_PER_QUERY == 400
    assert bank.item_ids_in_chapters(chapters) == {ids["1.1"], ids["900.1"]}


def _book_card(exercise_id: str) -> PendingQuestion:
    """A card posed from a book exercise: the same provenance identity the picker writes."""
    card = _bank_card(exercise_id, question_id="qb-book")
    card.provenance["source_type"] = "book_exercise"
    return card


def test_a_later_attempt_on_a_shown_book_exercise_is_not_independent(store: LearningStore) -> None:
    from deeptutor.learning.book_exercise import ExerciseCandidate

    candidate = ExerciseCandidate.from_row(
        1, {"text": "习题 6 SYNTH 求 3+4 的值。", "document_key": "doc-book", "page_index": 30}
    )
    assert candidate is not None
    _ingest(store, [candidate.exercise_id])
    progress, interaction = _grade(store, _book_card(candidate.exercise_id))
    assert interaction.result["independent"] is False
    assert progress.quiz_attempts[-1].independent is False
    assert progress.mastery_theta["kp1"] == 1000.0
