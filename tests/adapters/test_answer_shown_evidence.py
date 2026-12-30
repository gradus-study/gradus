"""Answers the learner has seen.

The tutor sends one ``hint_given`` event per exposure. ``kind = "answer_shown"`` names bank items
(``payload.exercise_ids``, the question-bank item ids): they leave later cards (``seen_exercise_ids``) and a later
attempt on one is not independent. ``kind = "chapter_answers_seen"`` names one chapter (``document_id`` and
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
from deeptutor.learning.qbank.store import QuestionBankStore, item_id_for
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


def seen_exercise_ids(
    store: LearningStore,
    path_id: str | None = None,
    *,
    user_id: str = "",
    bank: Any = None,
) -> set[str]:
    seen, chapters = LearningService(store).seen_exercises(path_id=path_id or "", user_id=user_id)
    if chapters and bank is not None:
        seen |= bank.item_ids_in_chapters(sorted(chapters))
    return seen


def _answer_shown(
    seq: int, exercise_ids: list[Any], *, turn_id: str = "turn-ans"
) -> dict[str, Any]:
    """The envelope the tutor builds (``learning_moves.answer_shown_data``): no move, no knowledge point."""
    return {
        "schema": "tm.learning_event.v6",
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
    seq: int, document_id: Any, chapter_key: Any, *, turn_id: str = "turn-ans"
) -> dict[str, Any]:
    envelope = _answer_shown(seq, [], turn_id=turn_id)
    envelope["move_subtype"] = "chapter_answers_seen"
    envelope["payload"] = {
        "document_id": document_id,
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
            "SELECT kind, exercise_id, document_id, chapter_key, user_id FROM tm_answer_exposures ORDER BY id"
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


def test_shown_item_is_recorded_as_seen_across_paths(store: LearningStore, tmp_path: Path) -> None:
    bank = QuestionBankStore(tmp_path / "qb" / "qb.sqlite3")
    add_source(bank, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    bank.upsert_batch(
        SRC_A, [item("39.4"), item("39.5", ordinal=2)], [solution("39.4"), solution("39.5")]
    )
    shown_id = item_id_for(SRC_A, "39.4")

    assert LearningService(store).seen_exercises(path_id="path1") == (set(), set())
    _ingest(store, [shown_id])
    seen, chapters = LearningService(store).seen_exercises(path_id="path1")
    assert seen == {shown_id}
    assert chapters == set()
    # The answer was shown on any path: every path of this learner treats the item as seen.
    assert LearningService(store).seen_exercises(path_id="another-path") == ({shown_id}, set())


def test_seen_ids_still_include_this_paths_attempts(store: LearningStore) -> None:
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT INTO tm_attempt_meta (attempt_ref, path_id, exercise_id) VALUES ('ref-1', 'path1', ?)",
            (OTHER,),
        )
    _ingest(store, [SHOWN])
    assert seen_exercise_ids(store, "path1") == {SHOWN, OTHER}


# ---- a later attempt on the shown item is not independent; other items are unaffected -------------------------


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


# ---- per-user isolation ------------------------------------------------------------------------------------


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


# ---- the snapshot does not expose pending exercise details -----------------------------------------------


def test_snapshot_does_not_expose_open_question_or_exercise_details() -> None:
    builder = MasterySnapshotBuilder()
    progress = _progress()
    progress.pending_question = _bank_card(SHOWN, practice_only=True)
    snapshot = builder.from_progress(progress)
    assert "open_question" not in snapshot
    assert SHOWN not in json.dumps(snapshot)


def test_snapshot_does_not_add_exercise_details_without_provenance() -> None:
    builder = MasterySnapshotBuilder()
    progress = _progress()
    card = _bank_card("")
    card.provenance = {}
    progress.pending_question = card
    assert "open_question" not in builder.from_progress(progress)


# ---- exposures are facts: kept in tm_answer_exposures, never voided -----------------------------------------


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


def test_chapter_scope_needs_both_keys(store: LearningStore) -> None:
    _ingest_events(store, [_chapter_seen(0, "doc-a", ""), _chapter_seen(1, "", "ch39")])
    assert _exposures(store) == []


# ---- the grade path: a shown item never counts toward mastery -------------------------------------------------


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
        "document_id": "doc-synthetic-a",
        "chapter_key": "ch39.2",
        "kind": "chapter_answers_seen",
    }
    assert payload_filter.apply(payload) == payload
    assert payload_filter.dropped == 0
    assert LearningPayloadFilter().apply({"document_id": "d" * 128}) == {"document_id": "d" * 128}

    payload_filter = LearningPayloadFilter()
    kept = payload_filter.apply(
        {"document_id": "d" * 129, "chapter_key": "第三章", "kind": "x" * 65, "exercise_ids": None}
    )
    assert kept == {}
    assert payload_filter.dropped == 4
    for bad in ("has space", "tab\tkey", "line\nkey", "nbsp\u00a0key", "del\x7fkey", ""):
        assert LearningPayloadFilter().apply({"document_id": bad}) == {}, bad
    assert LearningPayloadFilter().apply({"document_id": ["doc-a"], "chapter_key": 39}) == {}


@pytest.mark.parametrize("outcome", ["done", "failed", "cancelled"])
def test_stable_chapter_reference_survives_reopen_and_duplicate_delivery(tmp_path, outcome):
    store = LearningStore(tmp_path / "learning")
    event = _chapter_seen(0, "synthetic-document-1", "chapter-2")
    _ingest_events(store, [event], outcome=outcome)
    _ingest_events(store, [event], outcome=outcome)
    reopened = LearningStore(tmp_path / "learning")
    assert _exposures(reopened) == [
        ("chapter_answers_seen", "", "synthetic-document-1", "chapter-2", LEARNER)
    ]
    with reopened._connect() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(tm_answer_exposures)")}
    assert "document_id" in columns
    assert "document_key" not in columns
    assert LearningService(reopened).seen_exercises(path_id="any-path") == (
        set(), {("synthetic-document-1", "chapter-2")}
    )


@pytest.mark.parametrize("new_path", ["renamed.txt", "archive/old.txt", "archive/renamed.txt"])
def test_chapter_learning_record_still_opens_the_same_document_after_move(tmp_path, new_path):
    from deeptutor.knowledge.document_registry import (
        document_path_for_id,
        move_library_document,
        register_library_document,
    )

    library = tmp_path / "synthetic-library"
    raw = library / "raw"
    raw.mkdir(parents=True)
    original = raw / "old.txt"
    original.write_text("Synthetic source body.", encoding="utf-8")
    metadata = library / "metadata.json"
    metadata.write_text(json.dumps({"library_search_label": "synthetic-library"}), encoding="utf-8")
    _label, document_id = register_library_document(metadata, "old.txt")
    store = LearningStore(tmp_path / "learning")
    result = _ingest_events(store, [_chapter_seen(0, document_id, "chapter-2")])
    assert result.events_count == 1

    destination = raw / new_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    original.rename(destination)
    move_library_document(metadata, document_id, new_path)

    reopened = LearningStore(tmp_path / "learning")
    _seen, chapters = LearningService(reopened).seen_exercises(path_id="any-path")
    assert chapters == {(document_id, "chapter-2")}
    recorded_id, chapter = next(iter(chapters))
    assert chapter == "chapter-2"
    assert document_path_for_id(metadata, recorded_id) == new_path
    assert (raw / document_path_for_id(metadata, recorded_id)).read_text() == "Synthetic source body."
    assert not original.exists()
    assert _exposures(reopened) == [
        ("chapter_answers_seen", "", document_id, "chapter-2", LEARNER)
    ]


def test_legacy_path_payload_cannot_create_a_chapter_reference(tmp_path):
    store = LearningStore(tmp_path / "learning")
    event = _chapter_seen(0, "synthetic-document-1", "chapter-2")
    event["payload"]["document_key"] = "old-name.pdf"
    del event["payload"]["document_id"]
    _ingest_events(store, [event])
    assert _exposures(store) == []
    with store._connect() as conn:
        payload = json.loads(conn.execute("SELECT payload_json FROM tm_events").fetchone()[0])
    assert payload == {
        "chapter_key": "chapter-2",
        "kind": "chapter_answers_seen",
        "source": "answer_request",
    }


def test_previous_event_version_is_rejected_without_recording_exposures(tmp_path):
    store = LearningStore(tmp_path / "learning")
    event = _chapter_seen(0, "synthetic-document-1", "chapter-2")
    event["schema"] = "tm.learning_event.v5"
    result = _ingest_events(store, [event])
    assert (result.status, result.error) == ("failed", "unknown_schema")
    assert _exposures(store) == []


def test_old_exposure_schema_requires_explicit_migration_without_changing_rows():
    from deeptutor.learning.db import LearningDataSchema

    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE tm_answer_exposures (document_key TEXT, chapter_key TEXT)")
        conn.execute("INSERT INTO tm_answer_exposures VALUES ('old-name.pdf', 'chapter-2')")
        with pytest.raises(RuntimeError, match="coordinated document id migration"):
            LearningDataSchema.ensure(conn)
        assert conn.execute("SELECT * FROM tm_answer_exposures").fetchall() == [
            ("old-name.pdf", "chapter-2")
        ]


def test_opening_legacy_learning_store_leaves_database_bytes_unchanged(tmp_path):
    learning_root = tmp_path / "legacy-learning"
    learning_root.mkdir()
    db_path = learning_root / "mastery.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE tm_answer_exposures (document_key TEXT, chapter_key TEXT)")
        conn.execute("INSERT INTO tm_answer_exposures VALUES ('old-name.pdf', 'chapter-2')")
    before = db_path.read_bytes()
    with pytest.raises(RuntimeError, match="coordinated document id migration"):
        LearningStore(learning_root)
    assert db_path.read_bytes() == before
    assert sorted(p.name for p in learning_root.iterdir()) == ["mastery.sqlite3"]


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
    event["payload"] = {"exercise_ids": [SHOWN], "document_id": "doc-a", "chapter_key": "ch39"}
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
