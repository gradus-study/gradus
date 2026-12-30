"""Source-kind visibility for the question bank store and book-exercise reader."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path

from tests.acceptance.question_bank.harness import (
    SRC_A,
    SRC_C,
    connect,
    qb_db_path,
    qbank_module,
    seeded_store,
)


def test_a_removed_source_kind_is_not_importable_but_stays_readable(tmp_path: Path) -> None:
    """An old open-bank row stays readable for admin views but is skipped by importable_sources."""
    store = seeded_store(tmp_path)
    with connect(qb_db_path(tmp_path)) as conn:
        conn.execute("UPDATE qb_sources SET kind = 'open_bank' WHERE source_id = ?", (SRC_C,))
        conn.commit()

    assert SRC_C not in {row["source_id"] for row in store.importable_sources()}
    assert any(row["source_id"] == SRC_C for row in store.list_sources())
    assert store.source_stats(SRC_C)["total"] == 1


def test_a_removed_source_kind_is_not_read_as_a_book_exercise_source(tmp_path: Path) -> None:
    """The book-exercise reader skips a row whose kind is no longer registered."""
    seeded_store(tmp_path)
    with connect(qb_db_path(tmp_path)) as conn:
        conn.execute("UPDATE qb_sources SET kind = 'open_bank' WHERE source_id = ?", (SRC_A,))
        conn.commit()

    rows = qbank_module("store").QuestionBankStore.read_exercise_sources(qb_db_path(tmp_path), ["kb-a"])

    assert [row["source_id"] for row in rows] == []


def test_a_third_party_source_is_still_a_registered_kind(tmp_path: Path) -> None:
    """Removing the open-bank importer did not drop the third-party kind an administrator can register."""
    seeded_store(tmp_path)
    with connect(qb_db_path(tmp_path)) as conn:
        conn.execute("UPDATE qb_sources SET kind = 'third_party' WHERE source_id = ?", (SRC_A,))
        conn.commit()

    rows = qbank_module("store").QuestionBankStore.read_exercise_sources(qb_db_path(tmp_path), ["kb-a"])

    assert [row["source_id"] for row in rows] == [SRC_A]
