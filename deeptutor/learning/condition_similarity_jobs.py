"""Run first-event comparisons under cross-worker, directed-pair leases."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import TYPE_CHECKING

from deeptutor.learning import fill_blank_jev
from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.condition_pair_repository import ConditionRef
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.prompts import LearningPrompts, strip_source_comments

if TYPE_CHECKING:
    from deeptutor.learning.application import LearningApplication

logger = logging.getLogger(__name__)


class ConditionSimilarityJobs:
    """The pool never runs model work on the teaching reply's event loop."""

    def __init__(self, application: LearningApplication) -> None:
        self._application = application

    def schedule(self) -> None:
        if not ObjectiveConditions.enabled():
            return
        # Capture before querying candidates: a delayed query is still an overlapping wake.
        scheduled_at = time.time_ns()
        for target, reference in self._application.pending_condition_similarity():
            ConditionJobs.shared().submit(
                self._application._root,
                "similarity:" + self._pair_key(target, reference),
                lambda target=target, reference=reference: self.run(
                    target, reference, scheduled_at=scheduled_at
                ),
                coalesce=True,
            )

    async def run(
        self,
        target: ConditionRef,
        reference: ConditionRef,
        *,
        scheduled_at: int = 0,
    ) -> None:
        if not ObjectiveConditions.enabled():
            return
        decision = None
        stale = False
        generation = None
        model_started = False
        try:
            generation, materials, finished_at = self._application.condition_similarity_materials(
                target, reference
            )
            stale = materials is None
            if materials is not None:
                if generation is None or (
                    scheduled_at and finished_at >= scheduled_at
                ):
                    return
                client = fill_blank_jev.default_client()
                if client is not None and ObjectiveConditions.enabled():
                    prompt = LearningPrompts.section("condition_similarity", "en")
                    target_text, source_text = [
                        json.dumps(
                            dict(
                                zip(
                                    ("course_name", "knowledge_point_name", "condition_text"),
                                    definition,
                                    strict=True,
                                )
                            ),
                            ensure_ascii=False,
                        )
                        for definition in materials
                    ]
                    question = strip_source_comments(prompt["question"]).format(
                        source=source_text, target=target_text
                    )
                    # A single choice keeps each request below the shared four-question cap.
                    model_started = True
                    response = await fill_blank_jev.call(
                        client,
                        {
                            "model": fill_blank_jev.model_name(),
                            "state": "",
                            "questions": {
                                "pair": {
                                    "type": "choice",
                                    "instructions": question,
                                    "criteria": {
                                        "similar": strip_source_comments(prompt["similar"]),
                                        "different": strip_source_comments(prompt["different"]),
                                    },
                                }
                            },
                        },
                    )
                    answer = response.get("answers", {}).get("pair", {}).get("choice")
                    if answer in ("similar", "different"):
                        decision = answer == "similar"
        except Exception:
            # Similarity is optional context, not part of the mastery judgement.
            logger.warning("Could not compare learning conditions", exc_info=True)
        if ObjectiveConditions.enabled() and (stale or model_started):
            try:
                # The lease remains held until the watermark and result commit together.
                self._application.finish_condition_similarity(
                    target, reference, decision, generation=generation,
                    finished_at_ns=time.time_ns() if model_started else None,
                )
            except Exception:
                logger.warning("Could not save learning condition comparison", exc_info=True)

    def _pair_key(self, target: ConditionRef, reference: ConditionRef) -> str:
        key = json.dumps(
            [self._application.scope.user_id, target.model_dump(), reference.model_dump()],
            sort_keys=True,
        )
        return hashlib.sha256(key.encode()).hexdigest()
