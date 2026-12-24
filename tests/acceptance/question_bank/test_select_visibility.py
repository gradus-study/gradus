"""Who may see which question-bank items.

A source with kb_name is visible only when the current user can resolve that knowledge base (the knowledge_access
seam). A hidden knowledge base must look exactly like a missing one. A source without kb_name (open-source bank) is
visible when enabled, whatever the knowledge-base access state.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path

from tests.acceptance.question_bank.harness import (
    DEFAULT_VISIBLE,
    SRC_A,
    SRC_B,
    SRC_C,
    connect,
    expected_item_id,
    ids,
    qb_db_path,
    qbank_module,
    seeded_store,
    select,
)


def _ids(result) -> set[str]:
    return {view.item_id for view in result.items}


def test_kb_bound_items_are_hidden_when_the_knowledge_base_is_not_accessible(tmp_path: Path, kb_access: dict) -> None:
    store = seeded_store(tmp_path)
    kb_access["allowed"] = {"kb-a"}

    result = select(store)

    assert _ids(result) == ids(DEFAULT_VISIBLE - {(SRC_B, "1.1")})
    assert expected_item_id(SRC_B, "1.1") not in _ids(result)


def test_access_is_checked_per_knowledge_base_name(tmp_path: Path, kb_access: dict) -> None:
    store = seeded_store(tmp_path)
    select(store)
    assert "kb-a" in kb_access["calls"]
    assert "kb-b" in kb_access["calls"]


def test_hidden_knowledge_base_looks_the_same_as_a_missing_one(tmp_path: Path, kb_access: dict) -> None:
    store = seeded_store(tmp_path)
    kb_access["allowed"] = {"kb-a"}

    hidden = select(store, kb_names=("kb-b",))
    missing = select(store, kb_names=("kb-never-created",))

    assert hidden.items == [] and missing.items == []
    assert hidden.reason == missing.reason == "qb_source_not_imported"


def test_open_source_without_kb_is_visible_when_no_knowledge_base_is_accessible(tmp_path: Path, kb_access: dict) -> None:
    store = seeded_store(tmp_path)
    kb_access["allowed"] = set()

    result = select(store)

    assert _ids(result) == ids({(SRC_C, "1.1")})
    assert result.reason == "ok"


def test_a_removed_source_kind_is_never_posed(tmp_path: Path) -> None:
    """An old open-bank row stays readable but is skipped by the picker."""
    store = seeded_store(tmp_path)
    with connect(qb_db_path(tmp_path)) as conn:
        conn.execute("UPDATE qb_sources SET kind = 'open_bank' WHERE source_id = ?", (SRC_C,))
        conn.commit()

    result = select(store)

    assert _ids(result) == ids(DEFAULT_VISIBLE - {(SRC_C, "1.1")})
    assert all(view.source_kind != "open_bank" for view in result.items)
    # Readers of the admin surface do not crash on the row; it is only not importable.
    assert SRC_C not in {row["source_id"] for row in store.importable_sources()}
    assert any(row["source_id"] == SRC_C for row in store.list_sources())
    assert store.source_stats(SRC_C)["total"] == 1


def test_a_removed_source_kind_is_not_read_as_a_book_exercise_source(tmp_path: Path) -> None:
    """The book-exercise reader skips a row whose kind is no longer registered."""
    store = seeded_store(tmp_path)
    with connect(qb_db_path(tmp_path)) as conn:
        conn.execute("UPDATE qb_sources SET kind = 'open_bank' WHERE source_id = ?", (SRC_A,))
        conn.commit()

    rows = qbank_module("store").QuestionBankStore.read_exercise_sources(qb_db_path(tmp_path), ["kb-a"])

    assert [row["source_id"] for row in rows] == []


def test_a_third_party_source_is_still_a_registered_kind(tmp_path: Path) -> None:
    """Removing the open-bank importer did not drop the third-party kind an administrator can register."""
    store = seeded_store(tmp_path)
    with connect(qb_db_path(tmp_path)) as conn:
        conn.execute("UPDATE qb_sources SET kind = 'third_party' WHERE source_id = ?", (SRC_A,))
        conn.commit()

    rows = qbank_module("store").QuestionBankStore.read_exercise_sources(qb_db_path(tmp_path), ["kb-a"])

    assert [row["source_id"] for row in rows] == [SRC_A]
