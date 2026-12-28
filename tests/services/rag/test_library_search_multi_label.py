"""Chunk type parsing behavior."""

from deeptutor.services.rag.pipelines.library_search.intent import ChunkType
from deeptutor.services.rag.pipelines.library_search.judge import (
    TypeAnswerParser,
    TypeQuestionBuilder,
)


def test_type_question_definitions_cover_the_supported_labels() -> None:
    criteria = TypeQuestionBuilder().build([1], "choice_rel")["type1"]["criteria"]
    assert criteria[ChunkType.DEFINITION]
    assert criteria[ChunkType.PROOF]
    assert criteria[ChunkType.EXERCISE]


def test_choice_relative_parser_keeps_selected_labels_above_threshold() -> None:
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
