"""Closed event vocabulary shared by academic validation and database DDL."""

from typing import ClassVar


class LearningDataVocabulary:
    """Closed value sets shared by the DDL, the ingest validator and the DT-produced events.

    ``ENVELOPE_SCHEMA``, ``TM_EVENT_TYPES`` and ``PHASES`` are a copy of the ``tm.learning_event.v3``
    definition, whose source of truth is ``tutor/plugin/tm/services/academic_contracts.py``;
    ``tests/contracts`` fails when they differ from the published schema. The five never-emitted v1
    types and the dead envelope fields are not on the wire.
    """

    ENVELOPE_SCHEMA = "tm.learning_event.v3"
    TM_EVENT_TYPES: ClassVar[tuple[str, ...]] = (
        "move_executed",
        "validator_result",
        "hint_given",
        "notation_introduced",
        "turn_focus",
    )
    #: Removed v1 types. Storage only: rows written before v2 stay readable and the ``tm_events``
    #: CHECK keeps accepting them, but the wire validator rejects them and nothing writes them again.
    LEGACY_TM_EVENT_TYPES: ClassVar[tuple[str, ...]] = (
        "prediction_recorded",
        "learner_explanation",
        "self_attribution",
        "misconception_clue",
        "monitoring_signal",
    )
    DT_EVENT_TYPES: ClassVar[tuple[str, ...]] = (
        "practice_requested",
        "practice_unavailable",
        "attempt_graded",
        "card_skipped",
    )
    PHASES: ClassVar[tuple[str, ...]] = ("forethought", "performance", "reflection", "")
    #: ``turn_focus`` closed sets (the published ``x-turn-focus`` annotation).
    TURN_FOCUS_RELATIONS: ClassVar[tuple[str, ...]] = ("teach", "qa")
    TURN_FOCUS_NAVIGATIONS: ClassVar[tuple[str, ...]] = (
        "continue",
        "next",
        "return",
        "new_topic",
        "none",
    )
    #: The six knowledge-point directions, in display order.
    FACETS: ClassVar[dict[str, str]] = {
        "math_proof": "数学证明",
        "math_representation": "数学表征",
        "physics_model": "物理模型",
        "computing": "计算编程",
        "clinical_reasoning": "临床推理",
        "life_mechanism": "生命机制",
    }
    VOID_REASONS: ClassVar[tuple[str, ...]] = (
        "superseded",
        "invalid",
        "turn_failed",
        "turn_cancelled",
    )
    #: Answer exposures (``tm_answer_exposures.kind``). ``answer_shown`` names bank items
    #: (``payload.exercise_ids``); ``chapter_answers_seen`` names one chapter (``document_key`` + ``chapter_key``).
    EXPOSURE_KINDS: ClassVar[tuple[str, ...]] = ("answer_shown", "chapter_answers_seen")
    INGEST_STATUSES: ClassVar[tuple[str, ...]] = ("ok", "partial", "failed", "none")

    @classmethod
    def event_types(cls) -> tuple[str, ...]:
        return cls.TM_EVENT_TYPES + cls.DT_EVENT_TYPES

    @classmethod
    def stored_event_types(cls) -> tuple[str, ...]:
        """Every type the ``tm_events`` CHECK accepts: the live wire types plus the pre-v2 history."""
        return cls.TM_EVENT_TYPES + cls.LEGACY_TM_EVENT_TYPES + cls.DT_EVENT_TYPES

    @staticmethod
    def sql_list(values: tuple[str, ...] | list[str]) -> str:
        """A quoted SQL value list for CHECK constraints (constants only, never user input)."""
        return ", ".join("'" + value.replace("'", "''") + "'" for value in values)
