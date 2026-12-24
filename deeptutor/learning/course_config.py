"""Course matching thresholds and limits."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass

from deeptutor.services.jev_thresholds import JevThresholds


@dataclass(frozen=True, slots=True)
class CourseMatchSettings:
    """Initial values. They are config values, not literals spread through the code."""

    auto_attach_min: float = JevThresholds.COURSE_AUTO_ATTACH_MIN
    auto_attach_margin: float = JevThresholds.COURSE_AUTO_ATTACH_MARGIN
    candidate_min: float = JevThresholds.COURSE_CANDIDATE_MIN
    shift_other_min: float = JevThresholds.COURSE_SHIFT_OTHER_MIN
    shift_current_max: float = JevThresholds.COURSE_SHIFT_CURRENT_MAX
    #: Upper bound on the time matching may add to a turn start.
    deadline_s: float = 3.0
    #: Courses offered to JEV, most recently updated first; literal hits are added beyond the cap.
    max_courses: int = 24
    #: Aliases named in one course question.
    max_question_aliases: int = 5
    #: The first user message is cut to this many characters before it is sent.
    max_message_chars: int = 1500
    #: Candidates shown on a card.
    max_candidates: int = 3
    #: Longest course name a suggestion may return.
    max_suggested_name_chars: int = 40


__all__ = ["CourseMatchSettings"]
