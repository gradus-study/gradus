"""The qb_item_gradable view decides which items may be scored.

Rules pinned here: V3 is never gradable; V2 is not gradable in this stage; V1 is gradable only with an official
solution or a verified one; a solution whose verification failed never makes an item gradable.
Verification states used: 'pending', 'verified', 'failed'.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path

import pytest

from tests.acceptance.question_bank.harness import (
    SRC_A,
    add_source,
    connect,
    expected_item_id,
    item,
    new_store,
    qb_db_path,
    solution,
)

CASES = [
    # (label, verifiability, solutions, expected gradable)
    ("V3 with official solution", "V3", [solution("n", origin="official")], False),
    ("V2 with official solution", "V2", [solution("n", origin="official")], False),
    ("V1 with official solution", "V1", [solution("n", origin="official")], True),
    ("V1 with official solution still pending", "V1", [solution("n", origin="official", verification="pending")], True),
    ("V1 with verified ai solution", "V1", [solution("n", origin="ai_generated", verification="verified")], True),
    ("V1 with unverified ai solution", "V1", [solution("n", origin="ai_generated", verification="pending")], False),
    ("V1 with failed ai solution", "V1", [solution("n", origin="ai_generated", verification="failed")], False),
    ("V1 official but verification failed", "V1", [solution("n", origin="official", verification="failed")], False),
    ("V1 without any solution", "V1", [], False),
    ("V3 without any solution", "V3", [], False),
]


@pytest.mark.parametrize(("label", "verifiability", "solutions", "gradable"), CASES, ids=[c[0] for c in CASES])
def test_gradable_view_follows_the_rules(
    tmp_path: Path, label: str, verifiability: str, solutions: list, gradable: bool
) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    number = "case"
    solutions = [dict(row, number_label=number) for row in solutions]
    store.upsert_batch(SRC_A, [item(number, verifiability=verifiability, status="active")], solutions)

    with connect(qb_db_path(tmp_path)) as conn:
        gradable_ids = {row[0] for row in conn.execute("SELECT item_id FROM qb_item_gradable")}

    expected = {expected_item_id(SRC_A, number)} if gradable else set()
    assert gradable_ids == expected, label


def test_view_lists_only_the_gradable_items_of_a_mixed_batch(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    store.upsert_batch(
        SRC_A,
        [
            item("1.1", verifiability="V1"),
            item("1.2", verifiability="V3"),
            item("1.3", verifiability="V2"),
            item("1.4", verifiability="V1"),
        ],
        [
            solution("1.1", origin="official"),
            solution("1.2", origin="official"),
            solution("1.3", origin="official"),
            solution("1.4", origin="ai_generated", verification="failed"),
        ],
    )

    with connect(qb_db_path(tmp_path)) as conn:
        gradable_ids = {row[0] for row in conn.execute("SELECT item_id FROM qb_item_gradable")}
    assert gradable_ids == {expected_item_id(SRC_A, "1.1")}
