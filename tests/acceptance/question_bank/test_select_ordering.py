"""select() ordering: priority_random (source rank, then a seeded hash) and book_order (chapter, then ordinal).

priority_random key, pinned here: (source rank, sha256(f"{seed}|{item_id}").hexdigest()), ascending, where the
source rank is textbook 0, companion 1, third_party 2, final_exam 3, postgrad_exam 4, then other kinds (workbook)
from 5; a kind outside the list (a legacy row, say) takes the same 5 rather than raising. The rank list is what
this test freezes. The same seed always yields the same order.
book_order key: (chapter_key, ordinal), ascending; the seed is ignored.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
from pathlib import Path

from tests.acceptance.question_bank.harness import (
    DEFAULT_VISIBLE,
    KIND_OF_SOURCE,
    SEED_ONE,
    SEED_TWO,
    SRC_A,
    expected_item_id,
    seeded_store,
    select,
)

RANK = {
    "textbook": 0,
    "companion": 1,
    "third_party": 2,
    "final_exam": 3,
    "postgrad_exam": 4,
    "workbook": 5,
}


def _priority_order(pairs: set[tuple[str, str]], seed: str) -> list[str]:
    def key(pair: tuple[str, str]) -> tuple[int, str]:
        item_id = expected_item_id(*pair)
        return RANK[KIND_OF_SOURCE[pair[0]]], hashlib.sha256(f"{seed}|{item_id}".encode()).hexdigest()

    return [expected_item_id(*pair) for pair in sorted(pairs, key=key)]


BOOK_ORDER = [
    (SRC_A, "1.1"),
    (SRC_A, "1.2"),
    (SRC_A, "1.3"),
    (SRC_A, "2.1"),
    (SRC_A, "2.2"),
    (SRC_A, "3.4"),
]


def test_priority_random_matches_the_frozen_key(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, order="priority_random", seed=SEED_ONE)
    assert [view.item_id for view in result.items] == _priority_order(DEFAULT_VISIBLE, SEED_ONE)


def test_priority_random_puts_textbook_before_companion_before_workbook(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, order="priority_random", seed=SEED_ONE)
    ranks = [RANK[view.source_kind] for view in result.items]
    assert ranks == sorted(ranks)
    assert [view.source_kind for view in result.items][-2:] == ["companion", "workbook"]


def test_priority_random_is_deterministic_for_a_seed_and_varies_between_seeds(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    first = [view.item_id for view in select(store, order="priority_random", seed=SEED_ONE).items]
    again = [view.item_id for view in select(store, order="priority_random", seed=SEED_ONE).items]
    other = [view.item_id for view in select(store, order="priority_random", seed=SEED_TWO).items]

    assert first == again
    assert _priority_order(DEFAULT_VISIBLE, SEED_ONE) != _priority_order(DEFAULT_VISIBLE, SEED_TWO)
    assert other == _priority_order(DEFAULT_VISIBLE, SEED_TWO)


def test_limit_takes_the_prefix_of_the_priority_order(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    full = [view.item_id for view in select(store, order="priority_random", seed=SEED_ONE).items]
    head = [view.item_id for view in select(store, order="priority_random", seed=SEED_ONE, limit=3).items]
    assert head == full[:3]


def test_book_order_follows_chapter_then_ordinal(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, kb_names=("kb-a",), order="book_order", seed=SEED_ONE)
    assert [view.item_id for view in result.items] == [expected_item_id(*pair) for pair in BOOK_ORDER]


def test_book_order_ignores_the_seed(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    one = [view.item_id for view in select(store, kb_names=("kb-a",), order="book_order", seed=SEED_ONE).items]
    two = [view.item_id for view in select(store, kb_names=("kb-a",), order="book_order", seed=SEED_TWO).items]
    assert one == two == [expected_item_id(*pair) for pair in BOOK_ORDER]
