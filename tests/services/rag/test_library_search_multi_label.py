# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search import chunk_types as chunk_types_module
from deeptutor.services.rag.pipelines.library_search.chunk_types import (
    ChunkIdentity,
    ChunkTypeCache,
)
from deeptutor.services.rag.pipelines.library_search.config import (
    DEFAULT_TYPE_SCHEME,
    DEFAULT_TYPE_THRESHOLD,
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.intent import ChunkType
from deeptutor.services.rag.pipelines.library_search.judge import (
    TypeAnswerParser,
    TypeQuestionBuilder,
)
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline


class TestMultiLabelContractExtensions:
    def test_type_defaults_are_consistent(self, tmp_path: Path) -> None:
        direct = LibrarySearchConfig()
        environment = LibrarySearchConfig.from_env({})
        cache = ChunkTypeCache(tmp_path, judge_model="judge")
        assert DEFAULT_TYPE_SCHEME == "noul"
        assert DEFAULT_TYPE_THRESHOLD == 0.3
        assert direct.type_scheme == environment.type_scheme == "noul"
        assert direct.type_threshold == environment.type_threshold == 0.3
        assert cache.type_scheme == DEFAULT_TYPE_SCHEME
        assert cache.type_threshold == DEFAULT_TYPE_THRESHOLD

    def test_non_string_type_scheme_raises_value_error(self) -> None:
        for value in ([], {}, 42, None):
            with pytest.raises(ValueError):
                LibrarySearchConfig(type_scheme=value)  # type: ignore[arg-type]

    def test_choice_relative_parser_keeps_all_selected_labels(self) -> None:
        decisions = TypeAnswerParser().parse_labels(
            {
                "type1": {
                    "choice": ChunkType.PROOF,
                    "probabilities": {
                        ChunkType.PROOF: 0.9,
                        ChunkType.DEFINITION: 0.6,
                        ChunkType.EXAMPLE: 0.2,
                    },
                }
            },
            [1],
            scheme="choice_rel",
            threshold=0.5,
        )
        assert decisions[1].labels == [ChunkType.PROOF, ChunkType.DEFINITION]
        assert decisions[1].confidences == [0.9, 0.6]

    def test_v2_question_definitions_are_used_by_both_schemes(self) -> None:
        builder = TypeQuestionBuilder()
        choice = builder.build([1], "choice_rel")["type1"]
        assert choice["criteria"] == {
            ChunkType.DEFINITION: (
                "给出术语或对象的定义、记号约定，或解剖学结构的组成/位置/走行等"
                "描述性界定（例：“肝门静脉由肠系膜上静脉和脾静脉汇合而成”）。"
            ),
            ChunkType.THEOREM_STATEMENT: (
                "定理、命题、引理、推论、公式、法则、性质的陈述本身（不含论证过程）。"
            ),
            ChunkType.PROOF: (
                "对某结论的论证、推导过程（含“证明”“Proof”段落、推导步骤）。"
            ),
            ChunkType.EXAMPLE: "带具体对象或数值的例子、例题及其解答。",
            ChunkType.APPLICATION: (
                "结论在具体问题、物理/工程/临床场景中的使用说明（非例题形式）。"
            ),
            ChunkType.EXERCISE: "练习题、习题列表（无论是否附答案）。",
            ChunkType.FIGURE: (
                "以图、表、图注为主要内容，或正文主要在说明一幅图/表。"
            ),
            ChunkType.OTHER: (
                "目录、前言、历史叙述、过渡文字、参考文献等不属于以上任何一类的内容。"
            ),
        }
        noul = builder.build([1], "noul")
        for label_index, (_label, definition) in enumerate(
            choice["criteria"].items()
        ):
            instructions = noul[f"noul1_{label_index}"]["instructions"]
            assert definition in instructions
            assert "只要这条资料中有完整一句以上该类内容就答是。" in instructions

    def test_other_is_removed_when_any_other_label_is_selected(self) -> None:
        decisions = TypeAnswerParser().parse_labels(
            {
                "type1": {
                    "choice": ChunkType.DEFINITION,
                    "probabilities": {
                        ChunkType.DEFINITION: 0.9,
                        ChunkType.OTHER: 0.8,
                    },
                }
            },
            [1],
            scheme="choice_rel",
            threshold=0.5,
        )
        assert decisions[1].labels == [ChunkType.DEFINITION]

        noul = TypeAnswerParser().parse_labels(
            {
                "noul1_0": {"noul": 0.8},
                "noul1_7": {"noul": 0.7},
            },
            [1],
            scheme="noul",
            threshold=0.5,
        )
        assert noul[1].labels == [ChunkType.DEFINITION]
        assert noul[1].confidences == [0.8]

    def test_other_is_retained_when_it_is_the_only_label(self) -> None:
        decisions = TypeAnswerParser().parse_labels(
            {
                "type1": {
                    "choice": ChunkType.OTHER,
                    "probabilities": {ChunkType.OTHER: 0.9},
                }
            },
            [1],
            scheme="choice_rel",
            threshold=0.5,
        )
        assert decisions[1].labels == [ChunkType.OTHER]

    def test_noul_parser_uses_zero_for_missing_questions(self) -> None:
        decisions = TypeAnswerParser().parse_labels(
            {"noul1_2": {"noul": 0.8}},
            [1],
            scheme="noul",
            threshold=0.5,
        )
        assert decisions[1].labels == [ChunkType.PROOF]

    def test_noul_fully_unanswered_or_invalid_is_unknown(self) -> None:
        unanswered = TypeAnswerParser().parse_labels(
            {},
            [1],
            scheme="noul",
            threshold=0.5,
        )
        invalid = TypeAnswerParser().parse_labels(
            {
                "noul1_0": {"noul": 1.5},
                "noul1_1": {"noul": 10**1000},
                "noul1_2": {"noul": "not-a-number"},
            },
            [1],
            scheme="noul",
            threshold=0.5,
        )
        assert unanswered[1].labels == []
        assert invalid[1].labels == []

    def test_noul_all_valid_answers_below_threshold_keeps_argmax(self) -> None:
        decisions = TypeAnswerParser().parse_labels(
            {
                "noul1_0": {"noul": 0.2},
                "noul1_2": {"noul": 0.4},
            },
            [1],
            scheme="noul",
            threshold=0.5,
        )
        assert decisions[1].labels == [ChunkType.PROOF]

    def test_invalid_probabilities_are_ignored_and_choice_falls_back(self) -> None:
        decisions = TypeAnswerParser().parse_labels(
            {
                "type1": {
                    "choice": ChunkType.THEOREM_STATEMENT,
                    "probabilities": {
                        ChunkType.DEFINITION: 1.5,
                        ChunkType.PROOF: -0.1,
                    },
                },
                "type2": {
                    "choice": ChunkType.DEFINITION,
                    "probabilities": {
                        ChunkType.DEFINITION: 0.9,
                        ChunkType.PROOF: 10**1000,
                    },
                },
            },
            [1, 2],
            scheme="choice_rel",
            threshold=0.5,
        )
        assert decisions[1].labels == [ChunkType.THEOREM_STATEMENT]
        assert decisions[2].labels == [ChunkType.DEFINITION]

        noul = TypeAnswerParser().parse_labels(
            {
                "noul1_0": {"noul": 1.5},
                "noul1_1": {"noul": -0.1},
                "noul1_2": {"noul": 0.4},
            },
            [1],
            scheme="noul",
            threshold=0.3,
        )
        assert noul[1].labels == [ChunkType.PROOF]

    def test_label_cache_is_keyed_by_scheme_and_threshold(self, tmp_path: Path) -> None:
        key = ChunkIdentity.of(
            {
                "document_key": "book.md",
                "locator_kind": "section",
                "page_index": None,
                "section": "Synthetic",
                "source_digest": "a" * 64,
                "content": "cache me",
            }
        )
        cache = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="choice_rel",
            type_threshold=0.5,
        )
        cache.put_labels_many(
            {key: [ChunkType.DEFINITION, ChunkType.THEOREM_STATEMENT]}
        )

        assert cache.get_labels_many([key]) == {
            key: [ChunkType.DEFINITION, ChunkType.THEOREM_STATEMENT]
        }
        other_threshold = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="choice_rel",
            type_threshold=0.6,
        )
        other_scheme = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="noul",
            type_threshold=0.5,
        )
        assert other_threshold.get_labels_many([key]) == {}
        assert other_scheme.get_labels_many([key]) == {}
        with sqlite3.connect(cache.path) as connection:
            columns = [
                str(row[1])
                for row in connection.execute(
                    "PRAGMA table_info(chunk_type_labels)"
                )
            ]
        assert "labels_json" in columns
        assert "type_threshold" in columns

    def test_label_cache_threshold_text_is_reversible(self, tmp_path: Path) -> None:
        key = ChunkIdentity.of(
            {
                "document_key": "book.md",
                "locator_kind": "section",
                "page_index": None,
                "section": "Synthetic",
                "source_digest": "a" * 64,
                "content": "threshold keys",
            }
        )
        first = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="choice_rel",
            type_threshold=0.30000000000001,
        )
        second = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="choice_rel",
            type_threshold=0.30000000000002,
        )
        assert first._threshold_key() != second._threshold_key()
        first.put_labels_many({key: [ChunkType.DEFINITION]})
        assert first.get_labels_many([key]) == {key: [ChunkType.DEFINITION]}
        assert second.get_labels_many([key]) == {}

    def test_label_cache_swallows_recursive_json_and_stays_available(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        key = ChunkIdentity.of(
            {
                "document_key": "book.md",
                "locator_kind": "section",
                "page_index": None,
                "section": "Synthetic",
                "source_digest": "a" * 64,
                "content": "dirty cache",
            }
        )
        cache = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="choice_rel",
            type_threshold=0.5,
        )
        cache.put_labels_many({key: [ChunkType.DEFINITION]})

        def recursive(_value: Any) -> Any:
            raise RecursionError("synthetic dirty cache")

        monkeypatch.setattr(chunk_types_module.json, "loads", recursive)
        assert cache.get_labels_many([key]) == {}
        assert cache.unavailable is False

    def test_label_cache_reads_dirty_other_with_exclusive_rule(
        self,
        tmp_path: Path,
    ) -> None:
        key = ChunkIdentity.of(
            {
                "document_key": "book.md",
                "locator_kind": "section",
                "page_index": None,
                "section": "Synthetic",
                "source_digest": "a" * 64,
                "content": "dirty exclusive cache",
            }
        )
        cache = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="choice_rel",
            type_threshold=0.5,
        )
        connection = cache._connection()
        try:
            connection.execute(
                """
                INSERT INTO chunk_type_labels (
                    chunk_id,
                    source_digest,
                    judge_model,
                    type_scheme,
                    type_threshold,
                    labels_json,
                    created_at,
                    inference_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key[0],
                    key[1],
                    cache.judge_model,
                    cache.type_scheme,
                    cache._threshold_key(),
                    json.dumps([ChunkType.OTHER, ChunkType.DEFINITION]),
                    1.0,
                    cache.label_inference_version,
                ),
            )
            connection.commit()
        finally:
            connection.close()

        assert cache.get_labels_many([key]) == {
            key: [ChunkType.DEFINITION]
        }

    def test_label_cache_v2_invalidates_old_version(self, tmp_path: Path) -> None:
        key = ChunkIdentity.of(
            {
                "document_key": "book.md",
                "locator_kind": "section",
                "page_index": None,
                "section": "Synthetic",
                "source_digest": "a" * 64,
                "content": "versioned labels",
            }
        )
        old = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="choice_rel",
            type_threshold=0.5,
            label_inference_version="multi_label_v1",
        )
        old.put_labels_many({key: [ChunkType.DEFINITION]})
        current = ChunkTypeCache(
            tmp_path,
            judge_model="judge",
            type_scheme="choice_rel",
            type_threshold=0.5,
        )
        assert current.get_labels_many([key]) == {}

    def test_source_exports_chunk_types_and_first_label(self) -> None:
        pipeline = object.__new__(LibrarySearchPipeline)
        candidate: dict[str, Any] = {
            "document_key": "book.md",
            "locator_kind": "section",
            "page_index": None,
            "section": "Synthetic",
            "source_digest": "a" * 64,
            "content": "source text",
            "snippet": "source text",
            "chunk_types": [ChunkType.THEOREM_STATEMENT, ChunkType.PROOF],
            "bm25_score": 1.0,
        }
        source = pipeline._source(candidate)
        assert source["chunk_types"] == [
            ChunkType.THEOREM_STATEMENT,
            ChunkType.PROOF,
        ]
        assert source["chunk_type"] == ChunkType.THEOREM_STATEMENT
        assert pipeline._source({"content": "plain"})["chunk_types"] == []
        assert pipeline._source({"content": "plain"})["chunk_type"] is None
