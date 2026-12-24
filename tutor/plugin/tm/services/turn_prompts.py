"""Registry-backed prompt composition for closed-set JEV.

Only runtime candidates and schema values are assembled here. Instruction text
belongs to prompt assets so inventory and golden checks cover the call.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from ..infra.prompt_registry import PromptRegistry
from .academic_contracts import PracticeRequestData


def turn_judgment_questions(
    points: Mapping[str, str],
    request_count: int,
) -> dict[str, Any]:
    """Build one JEV batch using real candidates and existing contract vocabularies."""
    questions = json.loads(PromptRegistry().get("turn_boundary/jev_questions.json"))
    criteria = questions.pop("request_criteria")
    restriction = questions.pop("book_restriction")
    if points:
        questions["knowledge_point"]["criteria"] = {
            **{f"kp_{i}": name for i, name in enumerate(points.values())},
            **questions["knowledge_point"]["criteria"],
        }
    else:
        questions.pop("knowledge_point")
    properties = PracticeRequestData.model_json_schema()["properties"]
    for name in ("question_type", "difficulty"):
        questions[name]["criteria"] = {
            **{value: value for value in properties[name]["enum"] if value},
            **questions[name]["criteria"],
        }
    for i in range(request_count):
        question = deepcopy(criteria)
        question["instructions"] = question["instructions"].format(i=i)
        questions[f"criteria_{i}"] = question
        question = deepcopy(restriction)
        question["instructions"] = question["instructions"].format(i=i)
        questions[f"restriction_{i}"] = question
    return questions
