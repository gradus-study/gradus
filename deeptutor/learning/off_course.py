# Modified by the Gradus project, 2026.
"""Recognize pending off-course learning turns and attach their evidence."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from deeptutor.learning.earlier_turns import EarlierTurnReader
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.prompts import LearningPrompts, strip_source_comments
from deeptutor.services.llm.config import get_llm_config
from deeptutor.services.llm.factory import complete_with_config
from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope
from deeptutor.utils.json_parser import parse_json_response

logger = logging.getLogger(__name__)


class OffCourseRecognition:
    """Process one hidden path's durable work while its path lease is held."""

    def __init__(self, application: Any) -> None:
        self._application = application

    async def drain(self, path_id: str) -> None:
        if not ObjectiveConditions.enabled():
            return
        for item in self._application.pending_off_course(path_id):
            if not ObjectiveConditions.enabled():
                return
            turn = await EarlierTurnReader.read(item["session_id"], item["turn_id"])
            if turn is None:
                continue
            student_message = next(
                (str(message.get("content") or "") for message in turn.messages if message.get("role") == "user"),
                "",
            )
            tutor_reply = next(
                (str(message.get("content") or "") for message in reversed(turn.messages) if message.get("role") == "assistant"),
                "",
            )
            if not student_message or not tutor_reply:
                continue
            item["student_message"] = self._summary(student_message, 120)
            item["tutor_reply"] = self._summary(tutor_reply, 200)
            course = self._application.get_course(item["course_id"])
            if course is None:
                continue
            extracted = await self._extract(course.canonical_name, student_message, tutor_reply)
            if extracted is None:
                continue
            name, scope = extracted
            if not name and not scope:
                self._application.skip_off_course(item)
                continue
            if not name or not scope:
                continue
            candidates = self._application.off_course_candidates(path_id)[:48]
            chosen = await self._match(name, scope, candidates)
            if chosen is False:
                chosen = None
            if isinstance(chosen, str):
                if not any(candidate["id"] == chosen for candidate in candidates):
                    chosen = None
                else:
                    item["kp_id"] = chosen
            result = self._application.finish_off_course(
                item, point_name=name, point_scope=scope
            )
            if result is None:
                continue
            actual_path, kp_id, version = result
            if not ObjectiveConditions.enabled():
                return
            await self._application._write_point_conditions(
                actual_path,
                kp_id,
                version,
                course_name=course.canonical_name,
                chapter="",
                prerequisites=(),
                course_goal="",
            )
            if ObjectiveConditions.enabled():
                from deeptutor.learning.judgement_jobs import JudgementJobs

                await JudgementJobs(self._application).drain(actual_path)

    async def _extract(
        self, course_name: str, student_message: str, tutor_reply: str
    ) -> tuple[str, str] | None:
        try:
            prompts = LearningPrompts.section("off_course_point_extract", "en")
            system = strip_source_comments(prompts["system"])
            user = strip_source_comments(prompts["user"]).format(
                course_name=course_name,
                student_message=student_message,
                tutor_reply=tutor_reply,
            )
            with task_llm_scope(TaskKind.OFF_COURSE_POINT_EXTRACT) as config:
                config = config or get_llm_config()
                if not config.model.strip():
                    return None
                response = await asyncio.wait_for(
                    complete_with_config(
                        config, prompt=user, system_prompt=system, max_retries=0
                    ),
                    timeout=60,
                )
            data = parse_json_response(response, fallback=None)
            if (
                not isinstance(data, dict)
                or set(data) != {"point_name", "scope"}
                or not all(isinstance(data[key], str) for key in ("point_name", "scope"))
            ):
                return None
            return data["point_name"].strip(), data["scope"].strip()
        except Exception:
            logger.warning("Could not extract an off-course point", exc_info=True)
            return None

    async def _match(
        self, name: str, scope: str, candidates: list[dict[str, str]]
    ) -> str | None | bool:
        if not candidates:
            return None
        from deeptutor.learning import fill_blank_jev

        try:
            client = fill_blank_jev.default_client()
            if client is None:
                return False
            prompt = LearningPrompts.section("off_course_point_match", "en")
            question = LearningPrompts.render(
                strip_source_comments(prompt["question"]), point_name=name, scope=scope
            )
            found: list[str | None] = []
            batches = [candidates[index : index + 24] for index in range(0, len(candidates), 24)]
            for batch in batches[:2]:
                criteria = {
                    **{
                        f"p{index}": f"{point['name']}；{point['scope']}"
                        for index, point in enumerate(batch, 1)
                    },
                    "none": strip_source_comments(prompt["none_label"]),
                }
                answer = await fill_blank_jev.call(
                    client,
                    {
                        "model": fill_blank_jev.model_name(),
                        "state": json.dumps(
                            {"point_name": name, "scope": scope}, ensure_ascii=False
                        ),
                        "questions": {
                            "point": {
                                "type": "choice",
                                "instructions": question,
                                "criteria": criteria,
                            }
                        },
                    },
                )
                answers = answer.get("answers") if isinstance(answer, dict) else None
                selected = answers.get("point") if isinstance(answers, dict) else None
                choice = selected.get("choice") if isinstance(selected, dict) else None
                if choice not in criteria:
                    return False
                found.append(batch[int(choice[1:]) - 1]["id"] if choice.startswith("p") else None)
            selected_ids = {item for item in found if item is not None}
            if len(selected_ids) > 1:
                return None
            return next(iter(selected_ids), None)
        except Exception:
            logger.warning("Could not match an off-course point", exc_info=True)
            return False

    @staticmethod
    def _summary(text: str, limit: int) -> str:
        return " ".join(str(text).split())[:limit] or " "
