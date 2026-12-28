"""Deterministic concept query variants."""

from deeptutor.services.rag.pipelines.library_search.concept_rounds import ConceptVariants
from deeptutor.services.rag.pipelines.library_search.intent import ChunkType


def test_definition_variants_follow_the_concept_script() -> None:
    assert ConceptVariants.of("初值问题", [ChunkType.DEFINITION]) == [
        "初值问题 称为",
        "所谓初值问题",
    ]
    assert ConceptVariants.of("bounded sequence", [ChunkType.DEFINITION]) == [
        "bounded sequence is called",
        "bounded sequence is defined as",
    ]


def test_need_more_variants_keep_the_planner_query_first() -> None:
    variants = ConceptVariants.need_more("Heine-Borel theorem", [ChunkType.THEOREM_STATEMENT])
    assert variants[0] == "Heine-Borel theorem"
    assert "Heine-Borel theorem 定理" in variants
    assert len(variants) == len(set(variants))
