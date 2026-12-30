"""Drain a path's durable judgement work under its condition-job lease."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from deeptutor.learning.earlier_turns import EarlierTurnReader
from deeptutor.learning.mastery_judgement import MasteryJudge
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.service import LearningService

if TYPE_CHECKING:
    from deeptutor.learning.application import LearningApplication


class JudgementJobs:
    """One invocation drains old turns before new ones, without polling or immediate retries."""

    def __init__(self, application: LearningApplication) -> None:
        self._application = application
        self._learning = LearningService(application._learning)
        self._records = self._learning.condition_records

    async def drain(self, path_id: str) -> None:
        """Process pending turns and recheck once after each batch for concurrent arrivals."""
        while ObjectiveConditions.enabled():
            pending = self._records.pending_judgements(path_id)
            if not pending:
                return
            for item in pending:
                if not ObjectiveConditions.enabled():
                    return
                if not await self._live(item):
                    self._records.skip_judgement(item)
                    continue
                started = time.monotonic()
                judge = MasteryJudge(self._learning)
                try:
                    progress = self._application.learning_job_progress(path_id)
                    for module in progress.modules if progress else ():
                        for point in module.knowledge_points:
                            if point.id in json.loads(item["points_json"]):
                                await self._application._write_point_conditions(
                                    path_id, point.id, point.objective_conditions_version
                                )
                    if not ObjectiveConditions.enabled():
                        return
                    progress = self._application.learning_job_progress(path_id)
                    points = (
                        {p.id: p for m in progress.modules for p in m.knowledge_points}
                        if progress
                        else {}
                    )
                    requested = json.loads(item["points_json"])
                    if any(key not in points for key in requested):
                        self._records.skip_judgement(item)
                        continue
                    if any(not points[key].objective_conditions for key in requested):
                        raise RuntimeError("Objective conditions not_written")
                    if not await self._live(item):
                        self._records.skip_judgement(item)
                        continue
                    if not ObjectiveConditions.enabled():
                        return
                    outcome = await judge.judge_turn(
                        path_id=path_id,
                        session_id=item["session_id"],
                        turn_id=item["turn_id"],
                        kp_ids=list(requested),
                    )
                except Exception as exc:
                    # This is the isolation boundary: judgement must not fail a teaching reply.
                    if not ObjectiveConditions.enabled():
                        return
                    self._records.finish_judgement(
                        item,
                        error=f"{type(exc).__name__}: {exc}",
                        measurements={
                            **judge.measurements,
                            "elapsed_seconds": time.monotonic() - started,
                        },
                    )
                    return
                if not ObjectiveConditions.enabled():
                    return
                self._records.finish_judgement(
                    item, outcome=outcome, measurements=judge.measurements
                )

    async def _live(self, item: dict) -> bool:
        return (
            self._records.judgement_is_live(item)
            and (await EarlierTurnReader.read_for_judgement(item["session_id"], item["turn_id"]))
            is not None
        )
