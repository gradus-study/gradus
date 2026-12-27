"""Validation tests for the library-search retrieval intent contract."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.services.rag.pipelines.library_search.intent import (
    ChunkType,
    IntentError,
    RetrievalIntent,
)


def test_chunk_types_are_the_eight_canonical_labels() -> None:
    assert ChunkType.ALL == (
        "定义",
        "定理陈述",
        "证明",
        "例题",
        "应用",
        "习题",
        "图表/插图",
        "其他",
    )
    assert all(ChunkType.is_valid(label) for label in ChunkType.ALL)
    assert not ChunkType.is_valid("定理")
    assert not ChunkType.is_valid(None)


def test_intent_normalizes_text_and_deduplicates_types_in_order() -> None:
    intent = RetrievalIntent.from_mapping(
        {
            "intent_id": "work_proof",
            "intent_text": "  prove the theorem  ",
            "required_types": ["定理陈述", "证明", "定理陈述"],
        }
    )

    assert intent.intent_text == "prove the theorem"
    assert intent.required_types == ("定理陈述", "证明")
    assert intent.is_unconstrained is False
    assert intent.to_public() == {
        "intent_id": "work_proof",
        "intent_text": "prove the theorem",
        "required_types": ["定理陈述", "证明"],
    }


def test_empty_required_types_are_unconstrained() -> None:
    intent = RetrievalIntent.from_mapping({"intent_id": "none"})
    assert intent.is_unconstrained is True
    assert intent.to_public()["required_types"] == []


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {"intent_id": ""},
        {"intent_id": "Has-Upper"},
        {"intent_id": "x" * 65},
        {"intent_id": "ok", "intent_text": "x" * 401},
        {"intent_id": "ok", "required_types": "定义"},
        {"intent_id": "ok", "required_types": ["not-a-type"]},
        {"intent_id": "ok", "extra": True},
    ],
)
def test_invalid_intent_mapping_raises(value: object) -> None:
    with pytest.raises(IntentError):
        RetrievalIntent.from_mapping(value)
