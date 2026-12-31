"""Validate and bound the optional learner-record wire block."""

from __future__ import annotations

import json
import logging
from typing import Any

from deeptutor.learning.learner_record import BuiltLearnerRecord
from deeptutor.learning.service import LearningService

from .learner_record_contract import LearnerRecordV1

logger = logging.getLogger(__name__)
SUMMARY_BUDGET_BYTES = 6 * 1024
#: The wire length of one summary line (``ShortText``); the full trait opens by its ref.
TRAIT_LINE_CHARS = 1000


def _clip_trait_lines(traits: list[dict[str, Any]]) -> bool:
    """Keep every trait on the wire: a line too long for the contract is clipped, never dropped."""
    clipped = 0
    for trait in traits:
        for key in ("situation", "how_to_use"):
            text = trait[key]
            if isinstance(text, str) and len(text) > TRAIT_LINE_CHARS:
                trait[key] = text[: TRAIT_LINE_CHARS - 1] + "…"
                clipped += 1
    if clipped:
        logger.warning("learner summary clipped a long trait line: lines=%d", clipped)
    return clipped > 0


async def build_learner_record(
    service: LearningService, *, snapshot: dict[str, Any] | None,
    course_name: str | None, session_id: str,
) -> BuiltLearnerRecord:
    facts = await service.build_learner_record(
        snapshot=snapshot, course_name=course_name, session_id=session_id
    )
    clipped = _clip_trait_lines(facts.summary["traits"])
    # Validate before trimming too: malformed source data is not a budget problem.
    value = LearnerRecordV1.model_validate(facts.summary).model_dump(mode="json", by_alias=True)
    if clipped:
        value["truncated"] = True

    def size() -> int:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))

    while size() > SUMMARY_BUDGET_BYTES:
        if value["conversations"]:
            value["conversations"].pop()
        else:
            prerequisites = [row for row in value["mastery"] if row["scope"] == "prerequisite"]
            if not prerequisites:
                break
            value["mastery"].remove(prerequisites[-1])
        value["truncated"] = True
    if size() > SUMMARY_BUDGET_BYTES:
        logger.warning("learner summary retained facts exceed budget: bytes=%d", size())
    value = LearnerRecordV1.model_validate(value).model_dump(mode="json", by_alias=True)
    refs = {
        row["ref"]
        for section in ("mastery", "traits", "conversations")
        for row in value[section]
    }
    return BuiltLearnerRecord(value, tuple(row for row in facts.entries if row.ref in refs))
