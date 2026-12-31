"""One place for every JEV decision cutoff.

JEV answers are probabilities in ``[0, 1]`` except for the library_search
``score`` questions, which are 0-3 judgements. Retrieval and learning both
consume them, so the defaults live here rather than beside one caller. This
module holds numbers only: ``LibrarySearchConfig`` still applies environment
overrides and ``CourseMatchSettings`` still exposes its own named fields.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations


class JevThresholds:
    """Every JEV cutoff, named by what it decides."""

    # --- library_search retrieval -------------------------------------------------
    #: A candidate pool passes Q-GATE at this JEV score (inclusive).
    QGATE_SCORE: float = 2.0
    #: A chunk-type label is kept at or above this per-label probability.
    TYPE_PROBABILITY: float = 0.3
    #: Parse-time fallback when a caller names no type threshold; production always passes the config value.
    TYPE_PARSE_DEFAULT_PROBABILITY: float = 0.5
    #: A candidate figure is kept at or above this probability (inclusive).
    FIGURE_PROBABILITY: float = 0.3
    #: A knowledge base answers before web at this qualified-type score.
    DEGRADED_BEFORE_WEB_SCORE: float = 1.4
    #: JEV floor of the soft per-concept top-k seat (inclusive).
    CONCEPT_SOFT_MIN_SCORE: float = 1.2
    #: A concept is covered when its best sub-question JEV reaches this score.
    CONCEPT_COVER_MIN_SCORE: float = 1.6
    #: JEV floor of a window-rescoring seed (inclusive).
    WINDOW_SEED_MIN_SCORE: float = 1.0
    #: Final returned sources below this JEV score are dropped; 0 disables it.
    FINAL_SOURCE_FLOOR_SCORE: float = 0.0
    #: Tree book/section/web candidates must reach this probability.
    TREE_CONFIDENCE_PROBABILITY: float = 0.5

    # --- course matching -------------------------------------------------------
    COURSE_AUTO_ATTACH_MIN: float = 0.85
    COURSE_AUTO_ATTACH_MARGIN: float = 0.25
    COURSE_CANDIDATE_MIN: float = 0.40
    COURSE_SHIFT_OTHER_MIN: float = 0.85
    COURSE_SHIFT_CURRENT_MAX: float = 0.30
    #: A draft candidate is recommended at or above this relevance probability.
    COURSE_DRAFT_MIN: float = 0.5


__all__ = ["JevThresholds"]
