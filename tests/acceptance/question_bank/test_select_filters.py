"""select() filters, the default visibility of items, limit bounds, exclusion, and the four result reasons."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path

import pytest

from tests.acceptance.question_bank.harness import (
    DEFAULT_VISIBLE,
    GRADABLE,
    SRC_A,
    SRC_B,
    SRC_C,
    SRC_D,
    add_source,
    ids,
    item,
    new_store,
    qbank_module,
    seeded_store,
    select,
    solution,
)


def _ids(result) -> set[str]:
    return {view.item_id for view in result.items}


def test_default_query_returns_visible_active_enabled_exercises(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    service = qbank_module("service")

    result = service.QuestionBankService(store).select(service.SelectQuery(limit=50))

    assert _ids(result) == ids(DEFAULT_VISIBLE)
    assert result.reason == "ok"
    assert result.total == len(DEFAULT_VISIBLE)


def test_kb_name_filter_narrows_to_one_knowledge_base(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, kb_names=("kb-b",))
    assert _ids(result) == ids({(SRC_B, "1.1")})


def test_document_key_filter(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, document_keys=("doc-a",))
    assert _ids(result) == ids({pair for pair in DEFAULT_VISIBLE if pair[0] == SRC_A})


def test_chapter_filter_is_a_prefix_match(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, chapter_keys=("ch02",))
    assert _ids(result) == ids({(SRC_A, "2.1"), (SRC_A, "2.2")})


def test_kp_label_filter_matches_any_label(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, kp_labels=("kp-1",))
    assert _ids(result) == ids({(SRC_A, "1.1"), (SRC_A, "1.2"), (SRC_B, "1.1")})


def test_qtype_filter(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, qtypes=("choice", "short"))
    assert _ids(result) == ids({(SRC_A, "1.1"), (SRC_B, "1.1"), (SRC_A, "1.2"), (SRC_C, "1.1")})


def test_difficulty_filter_treats_null_difficulty_as_unrestricted(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, difficulty="hard")
    # easy (1.1, C 1.1) and medium (2.2) are excluded; NULL difficulty (1.2, 2.1, 3.4, B 1.1) and hard (1.3) are kept.
    assert _ids(result) == ids({(SRC_A, "1.2"), (SRC_A, "1.3"), (SRC_A, "2.1"), (SRC_A, "3.4"), (SRC_B, "1.1")})


def test_difficulty_none_means_no_difficulty_filter(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    assert _ids(select(store, difficulty=None)) == ids(DEFAULT_VISIBLE)


def test_gradable_only_keeps_only_gradable_items(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    assert _ids(select(store, gradable_only=True)) == ids(GRADABLE)


def test_gradable_only_defaults_to_false(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    service = qbank_module("service")
    result = service.QuestionBankService(store).select(service.SelectQuery(limit=50))
    # V3 proof (1.3) is not gradable but is still returned by default.
    assert ids({(SRC_A, "1.3")}) <= _ids(result)


def test_kinds_default_to_exercise_and_can_be_widened(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    assert _ids(select(store, kinds=("example",))) == ids({(SRC_A, "3.3")})
    service = qbank_module("service")
    result = service.QuestionBankService(store).select(service.SelectQuery(limit=50))
    assert ids({(SRC_A, "3.3")}).isdisjoint(_ids(result))


def test_exclude_item_ids_removes_items(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, exclude_item_ids=tuple(ids({(SRC_A, "1.1"), (SRC_C, "1.1")})))
    assert _ids(result) == ids(DEFAULT_VISIBLE - {(SRC_A, "1.1"), (SRC_C, "1.1")})
    assert result.reason == "ok"


def test_allow_repeat_ignores_the_exclusion_list(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    excluded = tuple(ids(DEFAULT_VISIBLE))
    result = select(store, exclude_item_ids=excluded, allow_repeat=True)
    assert _ids(result) == ids(DEFAULT_VISIBLE)
    assert result.reason == "ok"


def test_limit_truncates_but_total_counts_every_match(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, limit=2)
    assert len(result.items) == 2
    assert result.total == len(DEFAULT_VISIBLE)
    assert _ids(result) <= ids(DEFAULT_VISIBLE)
    assert result.reason == "ok"


@pytest.mark.parametrize("limit", [1, 50])
def test_limit_bounds_accepted_at_the_edges(tmp_path: Path, limit: int) -> None:
    store = seeded_store(tmp_path)
    assert len(select(store, limit=limit).items) == min(limit, len(DEFAULT_VISIBLE))


@pytest.mark.parametrize("limit", [0, 51])
def test_limit_outside_one_to_fifty_is_rejected(tmp_path: Path, limit: int) -> None:
    store = seeded_store(tmp_path)
    with pytest.raises(ValueError):
        select(store, limit=limit)


def test_reason_no_match_when_sources_exist_but_filters_match_nothing(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, qtypes=("fill",))
    assert result.items == []
    assert result.reason == "qb_no_match"


def test_reason_exhausted_when_every_match_was_already_done(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, kb_names=("kb-a",), exclude_item_ids=tuple(ids(DEFAULT_VISIBLE)))
    assert result.items == []
    assert result.reason == "qb_exhausted"


def test_reason_source_not_imported_for_an_unknown_knowledge_base(tmp_path: Path) -> None:
    store = seeded_store(tmp_path)
    result = select(store, kb_names=("kb-missing",))
    assert result.items == []
    assert result.reason == "qb_source_not_imported"


def test_reason_source_not_imported_when_the_only_source_is_disabled(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_D, kind="textbook", kb_name=None, document_key="doc-d", enabled=False)
    store.upsert_batch(SRC_D, [item("1.1", document_key="doc-d")], [solution("1.1")])

    result = select(store)
    assert result.items == []
    assert result.reason == "qb_source_not_imported"


def test_reason_source_not_imported_when_the_enabled_source_has_no_active_items(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    add_source(store, SRC_C, kind="workbook", enabled=True, license="CC BY 4.0")
    store.upsert_batch(SRC_C, [item("1.1", status="draft", document_key="doc-c")], [solution("1.1")])

    result = select(store)
    assert result.items == []
    assert result.reason == "qb_source_not_imported"

