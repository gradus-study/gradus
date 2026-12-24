"""Mapping a selected ItemView to a PendingQuestion, the practice source type, and the already-done exercise ids.

Question-type mapping pinned here: choice -> choice; fill, calculation, short -> short; essay, proof, synthesis,
design -> open. An open card is practice_only (provenance.practice_only True) unless the caller passes a worked
solution text, which the grader scores point by point. The expected answer is taken only from the solution passed by the
server-side caller (a mapping with final_answer, accepted_answers, text); with no solution it is empty.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path

import pytest

from tests.acceptance.question_bank.harness import (
    ALL_QTYPES,
    CHOICE_OPTIONS,
    add_source,
    connect,
    item,
    new_store,
    qbank_module,
    select,
    solution,
)

QTYPE_MAP = {
    "choice": "choice",
    "fill": "short",
    "calculation": "short",
    "short": "short",
    "essay": "open",
    "proof": "open",
    "synthesis": "open",
    "design": "open",
}
OPEN_TYPES = {"essay", "proof", "synthesis", "design"}
PROVENANCE_KEYS = {
    "exercise_id",
    "source_type",
    "book",
    "chapter",
    "number_label",
    "answer_status",
    "verifiability",
}


@pytest.fixture
def map_store(tmp_path: Path):
    store = new_store(tmp_path)
    add_source(store, "src-map", kind="textbook", kb_name=None, document_key="doc-map", enabled=True)
    items = [
        item(
            f"q-{qtype}",
            qtype=qtype,
            is_proof=qtype == "proof",
            verifiability="V1",
            document_key="doc-map",
            chapter_key="ch04",
            chapter_label="SYNTH chapter 4",
            ordinal=index + 1,
            options=CHOICE_OPTIONS if qtype == "choice" else [],
            kp_labels=["kp-9"],
        )
        for index, qtype in enumerate(ALL_QTYPES)
    ]
    solutions = [solution(f"q-{qtype}", final="SYNTH-FINAL") for qtype in ALL_QTYPES]
    store.upsert_batch("src-map", items, solutions)
    return store


def _selected(store, qtype: str):
    result = select(store, qtypes=(qtype,))
    assert len(result.items) == 1, qtype
    return result.items[0]


@pytest.mark.parametrize("qtype", ALL_QTYPES)
def test_question_type_mapping(map_store, qtype: str) -> None:
    from deeptutor.learning.models import PendingQuestion

    view = _selected(map_store, qtype)
    pending = qbank_module("service").to_pending_question(view, solution(f"q-{qtype}", final="SYNTH-FINAL"))

    assert isinstance(pending, PendingQuestion)
    assert pending.question_type == QTYPE_MAP[qtype]


@pytest.mark.parametrize("qtype", sorted(OPEN_TYPES))
def test_open_types_are_marked_practice_only(map_store, qtype: str) -> None:
    view = _selected(map_store, qtype)
    pending = qbank_module("service").to_pending_question(view, None)
    assert pending.provenance["practice_only"] is True


@pytest.mark.parametrize("qtype", sorted(OPEN_TYPES))
def test_open_types_with_a_worked_solution_are_scored(map_store, qtype: str) -> None:
    view = _selected(map_store, qtype)
    pending = qbank_module("service").to_pending_question(view, solution(f"q-{qtype}", final="SYNTH-FINAL"))
    assert "practice_only" not in pending.provenance


@pytest.mark.parametrize("qtype", sorted(OPEN_TYPES))
def test_open_types_with_only_a_final_answer_stay_practice_only(map_store, qtype: str) -> None:
    view = _selected(map_store, qtype)
    bare = {**solution(f"q-{qtype}", final="SYNTH-FINAL"), "text": ""}
    pending = qbank_module("service").to_pending_question(view, bare)
    assert pending.provenance["practice_only"] is True


def test_provenance_carries_the_anchor_fields(map_store) -> None:
    view = _selected(map_store, "choice")
    pending = qbank_module("service").to_pending_question(view, None)

    assert PROVENANCE_KEYS <= set(pending.provenance)
    assert pending.provenance["exercise_id"] == view.item_id
    assert pending.provenance["source_type"] == "textbook"
    assert pending.provenance["book"] == "SYNTH src-map"
    assert pending.provenance["chapter"] == "SYNTH chapter 4"
    assert pending.provenance["number_label"] == "q-choice"
    assert pending.provenance["verifiability"] == "V1"
    assert pending.provenance["answer_status"] == "official"


def test_expected_answer_comes_only_from_the_server_side_solution(map_store) -> None:
    view = _selected(map_store, "short")
    with_solution = qbank_module("service").to_pending_question(
        view, solution("q-short", final="SYNTH-FINAL", variant="")
    )
    assert with_solution.expected_answer == "SYNTH-FINAL"
    assert "SYNTH-FINAL" in with_solution.accepted_answers

    without = qbank_module("service").to_pending_question(view, None)
    assert without.expected_answer == ""


def test_choice_options_become_pending_options(map_store) -> None:
    view = _selected(map_store, "choice")
    pending = qbank_module("service").to_pending_question(view, None)
    assert [(option.label, option.body) for option in pending.options] == [
        ("A", "SYNTH option A"),
        ("B", "SYNTH option B"),
    ]


def test_prompt_is_the_stem_and_the_question_id_is_set(map_store) -> None:
    view = _selected(map_store, "fill")
    pending = qbank_module("service").to_pending_question(view, None)
    assert pending.prompt == "SYNTH stem q-fill"
    assert pending.question_id


def test_seen_exercise_ids_reads_only_this_paths_exercise_ids(tmp_path: Path) -> None:
    from deeptutor.learning.storage import LearningStore

    mastery = LearningStore(root=tmp_path / "learning")
    rows = [
        ("ref-1", "path-1", "ex-1"),
        ("ref-2", "path-1", "ex-2"),
        ("ref-3", "path-1", None),
        ("ref-4", "path-2", "ex-3"),
    ]
    with connect(mastery.db_path) as conn:
        conn.executemany(
            "INSERT INTO tm_attempt_meta (attempt_ref, path_id, exercise_id) VALUES (?, ?, ?)", rows
        )
        conn.commit()

    seen = qbank_module("service").seen_exercise_ids(mastery, "path-1")
    assert set(seen) == {"ex-1", "ex-2"}
    assert set(qbank_module("service").seen_exercise_ids(mastery, "path-missing")) == set()
