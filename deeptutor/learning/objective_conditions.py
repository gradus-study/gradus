"""Write and independently check conditions; the caller commits the learning aggregate."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import json
from typing import Any, Literal
from uuid import uuid4

from deeptutor.learning.models import KnowledgePoint
from deeptutor.learning.point_objective import PointObjective
from deeptutor.learning.prompts import LearningPrompts
from deeptutor.services.config.runtime_settings import get_runtime_settings_service
from deeptutor.services.llm.config import get_llm_config
from deeptutor.services.llm.factory import complete_with_config
from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope
from deeptutor.utils.json_parser import parse_json_response

ObjectiveConditionsResult = Literal["ok", "needs_rewrite", "not_written", "disabled"]


class ObjectiveConditions:
    """The switch, and writing a point's conditions with an independent check."""

    @staticmethod
    def enabled() -> bool:
        """Whether learning writes may use the new student model; defaults to false."""
        return get_runtime_settings_service().load_system()["student_model_enabled"]

    @classmethod
    async def write(
        cls,
        point: KnowledgePoint,
        *,
        course_name: str,
        chapter: str,
        prerequisites: Sequence[str],
        course_goal: str,
        book_excerpt: str = "",
        student_request: str = "",
        point_scope: str = "",
    ) -> ObjectiveConditionsResult:
        """Fill a point in place for the caller's existing learning-store transaction.

        Disabled or failed writes leave the point unchanged. Successful conditions are
        reused unless student_request asks for an edit; 待改 (needs rewrite) conditions
        are retried on the next call. The caller supplies any authorized book excerpt;
        this module never accesses evidence. ``point_scope`` is the scope an off-course point
        was created with; it sets the depth where there is no chapter or course goal.
        Each step uses its task model when one is configured, otherwise the default model.
        """
        if not cls.enabled():
            return "disabled"
        if (
            not student_request
            and point.objective_conditions_status == "ok"
            and point.objective_conditions
        ):
            return "ok"

        values = {
            "point_name": point.name,
            "point_scope": point_scope,
            "course_name": course_name,
            "chapter": chapter,
            "prerequisites": "\n".join(prerequisites),
            "course_goal": course_goal,
            "book_excerpt": book_excerpt,
            "student_request": student_request,
        }
        revision = ""
        for _ in range(4):
            try:
                written = await cls._call(
                    TaskKind.OBJECTIVE_CONDITIONS_WRITE, **values, revision=revision
                )
                conditions = written.get("conditions") if isinstance(written, dict) else None
                # A broken JSON shape is a failed write, not a condition set we can store.
                if not isinstance(conditions, list) or any(
                    not isinstance(item, str) for item in conditions
                ):
                    return "not_written"
            except Exception:  # The failed model boundary must never fail the teaching turn.
                return "not_written"

            problem = PointObjective.conditions_problem(conditions)
            findings: list[dict[str, Any]] = []
            if problem is None:
                try:
                    checked = await cls._call(
                        TaskKind.OBJECTIVE_CONDITIONS_CHECK,
                        **values,
                        conditions=json.dumps(conditions, ensure_ascii=False),
                    )
                    if not cls._complete_check(checked, len(conditions)):
                        problem = "检查输出不完整"
                    elif checked["found"]:
                        findings = checked["findings"]
                        problem = "找到了双重标准，请根据两种表现重写条件。"
                except Exception:  # Checking is independent and shares the same rewrite budget.
                    problem = "检查输出不完整"

            if problem is None:
                point.objective_conditions = conditions
                point.objective_conditions_status = "ok"
                point.objective_conditions_version = uuid4().hex
                return "ok"
            revision = json.dumps(
                {"conditions": conditions, "problem": problem, "findings": findings},
                ensure_ascii=False,
            )

        point.objective_conditions = conditions
        point.objective_conditions_status = "needs_rewrite"
        point.objective_conditions_version = uuid4().hex
        return "needs_rewrite"

    @staticmethod
    async def _call(kind: TaskKind, **values: str) -> Any:
        prompts = LearningPrompts.section(str(kind))
        # Each call site names its kind, so the task-model check can list them.
        scope = (
            task_llm_scope(TaskKind.OBJECTIVE_CONDITIONS_WRITE)
            if kind == TaskKind.OBJECTIVE_CONDITIONS_WRITE
            else task_llm_scope(TaskKind.OBJECTIVE_CONDITIONS_CHECK)
        )
        with scope as config:
            # Without a task override the step runs on the configured default model.
            config = config or get_llm_config()
            if not config.model.strip():
                raise ValueError(f"No model configured for {kind}")
            response = await asyncio.wait_for(
                complete_with_config(
                    config,
                    prompt=prompts["user"].format(**values),
                    system_prompt=prompts["system"],
                    max_retries=0,
                ),
                timeout=60,
            )
        return parse_json_response(response, fallback=None)

    @staticmethod
    def _complete_check(data: Any, count: int) -> bool:
        if not isinstance(data, dict) or type(data.get("found")) is not bool:
            return False
        findings = data.get("findings")
        if not isinstance(findings, list):
            return False
        if not data["found"]:
            return not findings
        return bool(findings) and all(
            isinstance(item, dict)
            and type(item.get("condition")) is int
            and 1 <= item["condition"] <= count
            and all(
                isinstance(item.get(key), str) and item[key].strip()
                for key in ("performance_a", "performance_b", "why_both_satisfy")
            )
            for item in findings
        )
