"""Answers never leave the server through select(): no answer-bearing key and no solution text in any result.

ANSWER_KEYS is the set the tm practice protocol already refuses (PracticeRequest.ANSWER_KEYS), plus any key that
starts with "correct_". The sentinel solution text below must never appear in any result payload.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

from tests.acceptance.question_bank.harness import SRC_A, add_source, item, new_store, qbank_module, select, solution

SENTINEL = "SYNTH-ANSWER-SENTINEL-7731"


def _answer_keys() -> frozenset[str]:
    from deeptutor.adapters.tm_service.practice import PracticeRequest

    return PracticeRequest.ANSWER_KEYS


def _is_answer_key(name: str) -> bool:
    lowered = str(name).strip().lower()
    return lowered in _answer_keys() or lowered.startswith("correct_")


def _walk_keys(value: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            keys.append(str(key))
            keys.extend(_walk_keys(child))
    elif isinstance(value, (list, tuple)):
        for child in value:
            keys.extend(_walk_keys(child))
    return keys


def _sentinel_store(root: Path) -> Any:
    store = new_store(root)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a", enabled=True)
    store.upsert_batch(
        SRC_A,
        [item("9.9", stem="SYNTH stem with a sentinel answer", qtype="short", verifiability="V1")],
        [solution("9.9", final=SENTINEL)],
    )
    return store


def test_item_view_declares_no_answer_field() -> None:
    service = qbank_module("service")
    names = {field.name for field in dataclasses.fields(service.ItemView)}
    assert not {name for name in names if _is_answer_key(name)}


def test_select_result_contains_no_answer_key_and_no_solution_text(tmp_path: Path) -> None:
    store = _sentinel_store(tmp_path)

    queries = [
        {},
        {"gradable_only": True},
        {"kinds": ("exercise",), "order": "book_order"},
    ]
    for extra in queries:
        result = select(store, **extra)
        assert [view.item_id for view in result.items], extra
        plain = dataclasses.asdict(result)
        payload = json.dumps(plain, ensure_ascii=False, default=str) + repr(result)
        assert SENTINEL not in payload, extra
        assert "worked solution" not in payload, extra
        assert not [key for key in _walk_keys(plain) if _is_answer_key(key)], extra


def test_select_result_keys_are_all_public_fields(tmp_path: Path) -> None:
    store = _sentinel_store(tmp_path)
    result = select(store)
    for view in result.items:
        public = dataclasses.asdict(view)
        assert not [key for key in public if _is_answer_key(key)]
