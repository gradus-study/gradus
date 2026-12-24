"""Fill ``kind`` / ``weight`` of nodes that were written without them.

A node the learner added by hand, imported from a book or a notebook, or kept from an older outline has no
structure fields. On save one outline-agent call classifies just those nodes; its answer is validated strictly
(every id present, every value inside its enum) and asked for once more when it is not. A call that fails or
stays invalid leaves the nodes as they are, so the path reads ``replan_required`` as before.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
from typing import Any

from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.outline_graph import OutlineFields
from deeptutor.learning.prompts import LearningPrompts, PromptValue
from deeptutor.services.llm import complete
from deeptutor.services.model_selection.granted import LLMNotGranted, granted_llm_scope
from deeptutor.utils.json_parser import parse_json_response

logger = logging.getLogger(__name__)


class OutlineClassifier:
    """One classification call for every node of a module set that lacks a structure field."""

    ATTEMPTS = 2
    # Compatibility aliases for callers that compare the classified system
    # prompt; the text is read from the module YAML pack on access so import
    # never depends on the pack being deployed.
    SYSTEM = PromptValue(("outline_classifier", "system"))
    PROMPT = PromptValue(("outline_classifier", "user"))

    @classmethod
    def system_prompt(cls) -> str:
        return cls.SYSTEM

    @classmethod
    def user_prompt(cls, payload: str) -> str:
        prompts = LearningPrompts.section("outline_classifier")
        return LearningPrompts.render(
            prompts["user"],
            kind=", ".join(OutlineFields.allowed("kind")),
            weight=", ".join(OutlineFields.allowed("weight")),
            nodes=payload,
        )

    @staticmethod
    def missing(modules: list[LearningModule]) -> list[tuple[LearningModule, KnowledgePoint]]:
        return [
            (module, point)
            for module in modules
            for point in module.knowledge_points
            if point.kind is None or point.weight is None
        ]

    async def fill(self, modules: list[LearningModule]) -> bool:
        """Classify the incomplete nodes in place; ``True`` when no node is left without its fields."""
        pending = self.missing(modules)
        if not pending:
            return True
        payload = json.dumps(
            [
                {
                    "id": point.id,
                    "module": module.name,
                    "name": point.name,
                    "type": point.type.value,
                }
                for module, point in pending
            ],
            ensure_ascii=False,
        )
        prompt = self.user_prompt(payload)
        by_id = {point.id: point for _, point in pending}
        for _ in range(self.ATTEMPTS):
            try:
                async with granted_llm_scope():
                    response = await complete(prompt=prompt, system_prompt=self.system_prompt())
            except LLMNotGranted:
                logger.info("outline not classified: the account has no language model")
                return False
            except Exception:  # noqa: BLE001 - a failed call leaves the path marked for re-planning
                logger.warning("outline classification failed", exc_info=True)
                return False
            if self._apply(parse_json_response(response, fallback=None), by_id):
                return True
        return not self.missing(modules)

    @staticmethod
    def _apply(data: Any, by_id: dict[str, KnowledgePoint]) -> bool:
        """Set the fields of every node answered with valid values; ``True`` when all were."""
        rows = data.get("nodes") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return False
        answered: set[str] = set()
        for row in rows:
            point = by_id.get(str(row.get("id") or "")) if isinstance(row, dict) else None
            if point is None or point.id in answered:
                continue
            parsed = OutlineFields.parse(row)
            if not parsed.complete:
                continue
            for name, value in parsed.values.items():
                setattr(point, name, value)
            answered.add(point.id)
        return answered == set(by_id)


__all__ = ["OutlineClassifier"]
